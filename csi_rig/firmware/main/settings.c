#include "settings.h"

#include <ctype.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#include "cmd.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "out.h"
#include "proto.h"

#define SETTINGS_SLOTS 4
#define SETTINGS_MAX_CALLBACKS 4
#define NVS_NAMESPACE "csi_rig"
#define NVS_KEY "settings"
#define BLOB_VERSION 1
#define BLOB_LEN (6 + SETTINGS_MAX_NAMED * 6)       // version, role, band, mode, channel, n_named, the MACs

static const char *TAG = "settings";

static const settings_t DEFAULTS = {
    .role = ROLE_IDLE, .band = BAND_2G, .channel = 6, .mode = MODE_HT20, .n_named = 0,
};

static const uint8_t CHANNELS_5G[] = {36, 40, 44, 48, 149, 153, 157, 161, 165};

// Every accepted change is built in the next slot and then published by one
// store of the pointer, so settings_get never shows a half-built set. Only
// the holder of s_lock writes.
static settings_t s_slots[SETTINGS_SLOTS];
static _Atomic(const settings_t *) s_current = &DEFAULTS;
static unsigned s_next_slot;
static atomic_uint s_generation;     // number of changes published; rises after each pointer store
static SemaphoreHandle_t s_lock;
static bool s_nvs_ok;
static settings_cb_t s_callbacks[SETTINGS_MAX_CALLBACKS];
static size_t s_n_callbacks;

static const char *const ROLE_NAMES[] = {"idle", "receiver"};
static const char *const BAND_NAMES[] = {"2g", "5g"};
static const char *const MODE_NAMES[] = {"ht20", "ht40", "he20"};
#define N_OF(a) (sizeof(a) / sizeof((a)[0]))

// ---- validation ----

static bool channel_valid(band_t band, uint8_t channel)
{
    if (band == BAND_2G) {
        return channel >= 1 && channel <= 11;
    }
    for (size_t i = 0; i < sizeof CHANNELS_5G; i++) {
        if (CHANNELS_5G[i] == channel) {
            return true;
        }
    }
    return false;
}

bool settings_ht40_partner(band_t band, uint8_t channel, bool *above)
{
    if (!channel_valid(band, channel)) {
        return false;
    }
    if (band == BAND_2G) {
        *above = channel <= 7;
        return true;
    }
    switch (channel) {
    case 36: case 44: case 149: case 157: *above = true; return true;
    case 40: case 48: case 153: case 161: *above = false; return true;
    default: return false;      // 165
    }
}

// A named device is a single station: not all zeros, and not a group address (which includes broadcast).
static bool mac_valid(const uint8_t mac[6])
{
    static const uint8_t zero[6];
    return !(mac[0] & 1) && memcmp(mac, zero, 6) != 0;
}

static bool settings_valid(const settings_t *s)
{
    if (s->role > ROLE_RECEIVER || s->band > BAND_5G || s->mode > MODE_HE20 ||
        !channel_valid(s->band, s->channel) || s->n_named > SETTINGS_MAX_NAMED) {
        return false;
    }
    bool above;
    if (s->mode == MODE_HT40 && !settings_ht40_partner(s->band, s->channel, &above)) {
        return false;       // a combination the radio can never start is a bad value
    }
    for (int i = 0; i < s->n_named; i++) {
        if (!mac_valid(s->named[i])) {
            return false;
        }
        for (int j = 0; j < i; j++) {
            if (memcmp(s->named[i], s->named[j], 6) == 0) {
                return false;
            }
        }
    }
    return true;
}

// ---- text to value, one function per key; each returns false for a bad value ----

static bool parse_enum(const char *v, const char *const *names, size_t n, int *out)
{
    for (size_t i = 0; i < n; i++) {
        if (strcmp(v, names[i]) == 0) {
            *out = (int)i;
            return true;
        }
    }
    return false;
}

static bool parse_channel(const char *v, uint8_t *out)
{
    size_t len = strlen(v);
    if (len < 1 || len > 3) {
        return false;
    }
    unsigned n = 0;
    for (size_t i = 0; i < len; i++) {
        if (!isdigit((unsigned char)v[i])) {
            return false;
        }
        n = n * 10 + (unsigned)(v[i] - '0');
    }
    if (n > 255) {
        return false;
    }
    *out = (uint8_t)n;
    return true;
}

static int hex_digit(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static bool parse_mac(const char *v, size_t len, uint8_t out[6])
{
    if (len != 17) {
        return false;
    }
    for (int i = 0; i < 6; i++) {
        int hi = hex_digit(v[i * 3]), lo = hex_digit(v[i * 3 + 1]);
        if (hi < 0 || lo < 0 || (i < 5 && v[i * 3 + 2] != ':')) {
            return false;
        }
        out[i] = (uint8_t)(hi << 4 | lo);
    }
    return true;
}

// "" or "aa:bb:cc:dd:ee:ff,11:22:..."; at most four.
static bool parse_named(const char *v, settings_t *s)
{
    s->n_named = 0;
    if (*v == '\0') {
        return true;
    }
    for (;;) {
        const char *end = strchr(v, ',');
        size_t len = end ? (size_t)(end - v) : strlen(v);
        if (s->n_named == SETTINGS_MAX_NAMED || !parse_mac(v, len, s->named[s->n_named])) {
            return false;
        }
        s->n_named++;
        if (!end) {
            return true;
        }
        v = end + 1;
    }
}

// Applies one pair to *s. Only the value's own syntax is checked here; the
// combination is checked by settings_valid once all pairs are applied.
static bool apply_pair(settings_t *s, const char *key, const char *value)
{
    int e;
    if (strcmp(key, "role") == 0) {
        if (!parse_enum(value, ROLE_NAMES, N_OF(ROLE_NAMES), &e)) return false;
        s->role = (role_t)e;
    } else if (strcmp(key, "band") == 0) {
        if (!parse_enum(value, BAND_NAMES, N_OF(BAND_NAMES), &e)) return false;
        s->band = (band_t)e;
    } else if (strcmp(key, "mode") == 0) {
        if (!parse_enum(value, MODE_NAMES, N_OF(MODE_NAMES), &e)) return false;
        s->mode = (phy_mode_t)e;
    } else if (strcmp(key, "channel") == 0) {
        return parse_channel(value, &s->channel);
    } else if (strcmp(key, "named") == 0) {
        return parse_named(value, s);
    } else {
        return false;
    }
    return true;
}

// ---- flash ----

static void blob_pack(const settings_t *s, uint8_t blob[BLOB_LEN])
{
    memset(blob, 0, BLOB_LEN);
    blob[0] = BLOB_VERSION;
    blob[1] = (uint8_t)s->role;
    blob[2] = (uint8_t)s->band;
    blob[3] = (uint8_t)s->mode;
    blob[4] = s->channel;
    blob[5] = s->n_named;
    memcpy(blob + 6, s->named, sizeof s->named);
}

static bool blob_unpack(const uint8_t *blob, size_t len, settings_t *s)
{
    if (len != BLOB_LEN || blob[0] != BLOB_VERSION) {
        return false;
    }
    memset(s, 0, sizeof *s);
    s->role = (role_t)blob[1];
    s->band = (band_t)blob[2];
    s->mode = (phy_mode_t)blob[3];
    s->channel = blob[4];
    s->n_named = blob[5];
    memcpy(s->named, blob + 6, sizeof s->named);
    return settings_valid(s);
}

// One blob under one key: NVS replaces it as a whole, so flash holds either
// the old settings or the new, never a mixture.
static esp_err_t save(const settings_t *s)
{
    if (!s_nvs_ok) {
        return ESP_ERR_INVALID_STATE;
    }
    uint8_t blob[BLOB_LEN];
    blob_pack(s, blob);
    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        return err;
    }
    err = nvs_set_blob(h, NVS_KEY, blob, sizeof blob);
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    return err;
}

static bool load(settings_t *s)
{
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &h) != ESP_OK) {
        return false;
    }
    uint8_t blob[BLOB_LEN + 1];        // one spare byte, so a blob that is too long is seen as such
    size_t len = sizeof blob;
    esp_err_t err = nvs_get_blob(h, NVS_KEY, blob, &len);
    nvs_close(h);
    return err == ESP_OK && blob_unpack(blob, len, s);
}

static int cmd_get(const char *args, char *msg, size_t cap);
static int cmd_set(const char *args, char *msg, size_t cap);

// ---- public ----

void settings_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    configASSERT(s_lock != NULL);

    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        // The partition holds nothing this firmware can use. Wi-Fi and the PHY calibration data live in the same
        // partition and are not this firmware's to keep: erasing them costs one recalibration at the next start.
        ESP_LOGW(TAG, "NVS unusable (%s), erasing it", esp_err_to_name(err));
        err = nvs_flash_erase();
        if (err == ESP_OK) {
            err = nvs_flash_init();
        } else {
            ESP_LOGE(TAG, "NVS erase failed (%s)", esp_err_to_name(err));
        }
    }
    s_nvs_ok = (err == ESP_OK);
    if (!s_nvs_ok) {
        ESP_LOGE(TAG, "NVS init failed (%s): settings will not be saved", esp_err_to_name(err));
    }

    settings_t loaded;
    if (s_nvs_ok && load(&loaded)) {
        s_slots[0] = loaded;
    } else {
        ESP_LOGI(TAG, "no usable settings in flash: defaults");
        s_slots[0] = DEFAULTS;
    }
    s_next_slot = 1;
    cmd_register("get", cmd_get);
    cmd_register("set", cmd_set);
    atomic_store_explicit(&s_current, &s_slots[0], memory_order_release);
}

const settings_t *settings_get(void)
{
    return atomic_load_explicit(&s_current, memory_order_acquire);
}

// The shared part of settings_set_kv and the `set` command: `next` is the
// complete new set. Check, save, publish. The caller holds s_lock, and calls notify_changed() after releasing it
// when *changed is set.
// ESP_ERR_INVALID_ARG: the combination is not valid. ESP_FAIL: flash would not take it. Either way nothing changed.
static esp_err_t commit(const settings_t *next, bool *changed)
{
    *changed = false;
    if (!settings_valid(next)) {
        return ESP_ERR_INVALID_ARG;
    }
    if (memcmp(next, settings_get(), sizeof *next) == 0) {
        return ESP_OK;          // accepted, nothing to save or announce
    }
    if (save(next) != ESP_OK) {
        return ESP_FAIL;
    }
    settings_t *slot = &s_slots[s_next_slot];
    s_next_slot = (s_next_slot + 1) % SETTINGS_SLOTS;
    *slot = *next;
    atomic_store_explicit(&s_current, slot, memory_order_release);
    atomic_fetch_add(&s_generation, 1);
    *changed = true;
    return ESP_OK;
}

// Called without s_lock held, so a slow callback holds up no other writer (nor settings_on_change).
// Each callback gets its own private copy.
static void notify_changed(const settings_t *published)
{
    settings_cb_t cbs[SETTINGS_MAX_CALLBACKS];
    xSemaphoreTake(s_lock, portMAX_DELAY);
    size_t n = s_n_callbacks;
    memcpy(cbs, s_callbacks, sizeof cbs);
    xSemaphoreGive(s_lock);
    for (size_t i = 0; i < n; i++) {
        settings_t copy = *published;
        cbs[i](&copy);
    }
}

// A copy of the slot the pointer names is whole if the writer has not begun to reuse that slot. It reuses a slot
// when it publishes change j+4 after the slot's own change j, and by then s_generation is at least j+3. The
// generation is read before the pointer, so the slot's change j is at least the generation read first (m);
// if at most two changes were published by the end of the copy, the generation is at most m+2 < j+3 and the
// copy is whole. Otherwise copy again. Never blocks; retries only while changes keep coming.
void settings_copy(settings_t *out)
{
    for (;;) {
        unsigned before = atomic_load(&s_generation);
        const settings_t *p = atomic_load_explicit(&s_current, memory_order_acquire);
        memcpy(out, p, sizeof *out);
        if (atomic_load(&s_generation) - before <= 2) {
            return;
        }
    }
}

esp_err_t settings_set_kv(const char *key, const char *value)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    settings_t next = *settings_get();      // only a writer changes it, and the writer holds the lock
    esp_err_t err = ESP_ERR_INVALID_ARG;
    bool changed = false;
    if (apply_pair(&next, key, value)) {
        err = commit(&next, &changed);
    }
    xSemaphoreGive(s_lock);
    if (changed) {
        notify_changed(&next);
    }
    return err;
}

size_t settings_format(char *out, size_t cap)
{
    settings_t copy;
    settings_copy(&copy);
    const settings_t *s = &copy;
    size_t n = (size_t)snprintf(out, cap, "role=%s;band=%s;channel=%u;mode=%s;named=",
                                ROLE_NAMES[s->role], BAND_NAMES[s->band], (unsigned)s->channel, MODE_NAMES[s->mode]);
    for (int i = 0; i < s->n_named; i++) {
        const uint8_t *m = s->named[i];
        char item[19];
        int len = snprintf(item, sizeof item, "%s%02x:%02x:%02x:%02x:%02x:%02x", i ? "," : "",
                           m[0], m[1], m[2], m[3], m[4], m[5]);
        if (n < cap) {
            snprintf(out + n, cap - n, "%s", item);
        }
        n += (size_t)len;
    }
    return n;
}

bool settings_send(void)
{
    char text[160];
    size_t n = settings_format(text, sizeof text);
    if (n >= sizeof text) {
        return false;       // cannot happen: the longest text is 121 characters (role=receiver, 5g channel 165, four named MACs)
    }
    return out_send(T_SETTINGS, text, (uint16_t)n, OUT_CONTROL);
}

void settings_on_change(settings_cb_t cb)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    configASSERT(s_n_callbacks < SETTINGS_MAX_CALLBACKS);
    s_callbacks[s_n_callbacks++] = cb;
    xSemaphoreGive(s_lock);
}

// ---- commands ----

static int cmd_get(const char *args, char *msg, size_t cap)
{
    (void)args;
    if (!settings_send()) {
        snprintf(msg, cap, "SETTINGS not queued");
        return ACK_BUSY;
    }
    return ACK_OK;
}

// `set k=v k=v ...`. All pairs are applied to a copy; the copy is checked as a whole before anything
// is saved or changed. msg gets the first bad pair.
static int cmd_set(const char *args, char *msg, size_t cap)
{
    char line[PROTO_MAX_PAYLOAD];
    if (strlen(args) >= sizeof line) {
        snprintf(msg, cap, "too long");
        return ACK_BAD_VALUE;
    }
    strcpy(line, args);

    xSemaphoreTake(s_lock, portMAX_DELAY);
    settings_t next = *settings_get();
    int status = ACK_OK;
    bool changed = false;
    int n_pairs = 0;
    char *save_ptr = NULL;
    for (char *pair = strtok_r(line, " ", &save_ptr); pair; pair = strtok_r(NULL, " ", &save_ptr)) {
        char *eq = strchr(pair, '=');
        bool ok = false;
        if (eq) {
            *eq = '\0';
            ok = apply_pair(&next, pair, eq + 1);
            *eq = '=';
        }
        if (!ok) {
            snprintf(msg, cap, "bad pair: %s", pair);
            status = ACK_BAD_VALUE;
            break;
        }
        n_pairs++;
    }
    if (status == ACK_OK && n_pairs == 0) {
        snprintf(msg, cap, "no pairs");
        status = ACK_BAD_VALUE;
    }
    if (status == ACK_OK) {
        esp_err_t err = commit(&next, &changed);
        if (err == ESP_ERR_INVALID_ARG) {
            // Every pair was fine alone; the result of all of them together is not (e.g. the channel on the band).
            snprintf(msg, cap, "bad pair: %s", args);
            status = ACK_BAD_VALUE;
        } else if (err != ESP_OK) {
            snprintf(msg, cap, "could not save to flash, nothing changed");
            status = ACK_BUSY;
        }
    }
    xSemaphoreGive(s_lock);
    if (changed) {
        notify_changed(&next);
    }

    if (status == ACK_OK && !settings_send()) {
        snprintf(msg, cap, "applied, SETTINGS not queued");
        return ACK_BUSY;
    }
    return status;
}
