#include "csi.h"

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "esp_err.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "out.h"
#include "proto.h"
#include "settings.h"
#include "status.h"

static const char *TAG = "csi";

static TaskHandle_t s_task;
static bool s_wifi_inited;      // esp_wifi_init done (kept across stop and start; it must never run twice)
static bool s_wifi_ready;       // and esp_wifi_set_storage and esp_wifi_set_mode done: a start retries only what failed
static bool s_running;          // Wi-Fi started and CSI on
static settings_t s_applied;    // band, channel, mode of the running radio
static bool s_failed;           // the last start was refused for the radio settings in s_failed_cfg
static settings_t s_failed_cfg;

// The settings that decide the radio. role and named are not part of it.
static bool same_radio(const settings_t *a, const settings_t *b)
{
    return a->band == b->band && a->channel == b->channel && a->mode == b->mode;
}

// ---- the callback: runs in the Wi-Fi task, copies and queues, never waits -------------------

static bool is_named(const settings_t *s, const uint8_t mac[6])
{
    for (unsigned i = 0; i < s->n_named && i < SETTINGS_MAX_NAMED; i++) {
        if (memcmp(s->named[i], mac, 6) == 0) {
            return true;
        }
    }
    return false;
}

static void csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    (void)ctx;
    g_counters.frames_heard++;
    if (info == NULL || info->buf == NULL) {
        return;
    }
    // One whole set of settings, never waiting for the command task, so a frame is judged by the old
    // named list or the new one, never a mix.
    settings_t s;
    settings_copy(&s);
    if (!is_named(&s, info->mac)) {
        return;                 // nothing leaves the board about this device
    }
    g_counters.frames_accepted++;

    const wifi_pkt_rx_ctrl_t *rc = &info->rx_ctrl;
    proto_csi_hdr_t h;
    memset(&h, 0, sizeof h);
    h.src_class = 1;
    h.flags = (info->first_word_invalid ? 1u : 0u) | (rc->rx_channel_estimate_info_vld ? 2u : 0u);
    memcpy(h.src_id, info->mac, 6);                 // the last two bytes stay 0
    h.rx_timestamp_us = rc->timestamp;
    h.cb_time_us = (uint64_t)esp_timer_get_time();
    h.rssi = (int8_t)rc->rssi;
    h.noise_floor = (int8_t)rc->noise_floor;
    h.channel = (uint8_t)rc->channel;
    h.second = (uint8_t)rc->second;
    h.rate = (uint8_t)rc->rate;
    h.bb_format = (uint8_t)rc->cur_bb_format;
    h.sig_len = (uint16_t)rc->sig_len;
    h.comp_gain = 1.0f;
    h.csi_len = info->len;
    // Named devices are not the rig: a dropped record is counted in dropped_ambient, so dropped_rig counts
    // records of the rig's own (the test pattern now, the rig's sender in step 2) and nothing else.
    out_send2(T_CSI, &h, sizeof h, info->buf, info->len, OUT_AMBIENT);
}

// ---- starting and stopping the radio: in the csi task only -----------------------------------

static void log_error(const char *what, esp_err_t err)
{
    char buf[96];
    buf[0] = LOG_ERROR;
    int n = snprintf(buf + 1, sizeof buf - 1, "csi: %s failed: %s", what, esp_err_to_name(err));
    if (n < 0) {
        return;
    }
    if ((size_t)n > sizeof buf - 2) {
        n = sizeof buf - 2;
    }
    out_send(T_LOG, buf, (uint16_t)(n + 1), OUT_CONTROL);
    ESP_LOGE(TAG, "%s failed: %s", what, esp_err_to_name(err));
}

#define STEP(call)                                  \
    do {                                            \
        esp_err_t e_ = (call);                      \
        if (e_ != ESP_OK) {                         \
            log_error(#call, e_);                   \
            return false;                           \
        }                                           \
    } while (0)

static void stop_radio(void)
{
    // Each call may report an error (nothing to stop); none of them matters on the way down.
    esp_wifi_set_csi(false);
    esp_wifi_set_promiscuous(false);
    esp_wifi_stop();
    s_running = false;
}

static wifi_second_chan_t second_channel(const settings_t *s)
{
    bool above = false;
    if (s->mode != MODE_HT40 || !settings_ht40_partner(s->band, s->channel, &above)) {
        return WIFI_SECOND_CHAN_NONE;       // on 5 GHz the radio pairs the channels itself and ignores this
    }
    return above ? WIFI_SECOND_CHAN_ABOVE : WIFI_SECOND_CHAN_BELOW;
}

static bool configure_radio(const settings_t *s)
{
    // Call order of Espressif's csi_recv example for the C5: start, band mode, protocols, bandwidths,
    // power save, channel; then promiscuous, CSI config, CSI callback, CSI on.
    bool above;
    if (s->mode == MODE_HT40 && !settings_ht40_partner(s->band, s->channel, &above)) {
        // settings_valid refuses this combination (the same rule, settings_ht40_partner), so `set` answers 2 and
        // a stored set that has it is not used: no test can reach this path any more. It stays as the board's
        // answer if one ever gets here: one LOG record, and the radio stays off.
        log_error("ht40 without a 40 MHz partner", ESP_ERR_NOT_SUPPORTED);
        return false;
    }
    const bool he = s->mode == MODE_HE20;
    wifi_protocols_t protocols = {
        .ghz_2g = (uint16_t)(WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N | (he ? WIFI_PROTOCOL_11AX : 0)),
        // v6.1.1 documents 5 GHz as a, an, an+ac, an+ac+ax: he20 asks for the full set. CSI of VHT frames stays
        // off (acquire_csi_vht = 0 below).
        .ghz_5g = (uint16_t)(WIFI_PROTOCOL_11A | WIFI_PROTOCOL_11N | (he ? (WIFI_PROTOCOL_11AC | WIFI_PROTOCOL_11AX) : 0)),
    };
    wifi_bandwidth_t bw = s->mode == MODE_HT40 ? WIFI_BW40 : WIFI_BW20;
    wifi_bandwidths_t bandwidths = { .ghz_2g = bw, .ghz_5g = bw };

    STEP(esp_wifi_start());
    STEP(esp_wifi_set_band_mode(s->band == BAND_2G ? WIFI_BAND_MODE_2G_ONLY : WIFI_BAND_MODE_5G_ONLY));
    STEP(esp_wifi_set_protocols(WIFI_IF_STA, &protocols));
    STEP(esp_wifi_set_bandwidths(WIFI_IF_STA, &bandwidths));
    STEP(esp_wifi_set_ps(WIFI_PS_NONE));
    STEP(esp_wifi_set_channel(s->channel, second_channel(s)));
    STEP(esp_wifi_set_promiscuous(true));

    wifi_csi_config_t cfg;
    memset(&cfg, 0, sizeof cfg);
    cfg.enable = 1;
    cfg.acquire_csi_legacy = 1;
    cfg.acquire_csi_force_lltf = 0;
    cfg.acquire_csi_ht20 = 1;
    cfg.acquire_csi_ht40 = 1;
    cfg.acquire_csi_vht = 0;
    cfg.acquire_csi_su = 1;
    cfg.acquire_csi_mu = 0;
    cfg.acquire_csi_dcm = 0;
    cfg.acquire_csi_beamformed = 0;
    cfg.acquire_csi_he_stbc_mode = 2;
    cfg.val_scale_cfg = 0;
    cfg.dump_ack_en = 0;
    STEP(esp_wifi_set_csi_config(&cfg));
    STEP(esp_wifi_set_csi_rx_cb(csi_rx_cb, NULL));
    STEP(esp_wifi_set_csi(true));
    return true;
}

static bool start_radio(const settings_t *s)
{
    if (!s_wifi_inited) {
        // No network interface is created: the board never connects, so it needs no IP stack.
        esp_err_t e = esp_event_loop_create_default();
        if (e != ESP_OK && e != ESP_ERR_INVALID_STATE) {
            log_error("esp_event_loop_create_default()", e);
            return false;
        }
        wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
        STEP(esp_wifi_init(&init));
        s_wifi_inited = true;           // at once: a second esp_wifi_init fails with ESP_ERR_INVALID_STATE for good
    }
    if (!s_wifi_ready) {
        STEP(esp_wifi_set_storage(WIFI_STORAGE_RAM));
        STEP(esp_wifi_set_mode(WIFI_MODE_STA));
        s_wifi_ready = true;            // a failure above is retried with the next start, without esp_wifi_init
    }
    if (!configure_radio(s)) {
        stop_radio();
        return false;
    }
    s_applied = *s;
    s_running = true;
    return true;
}

static void csi_task(void *arg)
{
    (void)arg;
    for (;;) {
        settings_t want;
        settings_copy(&want);
        const bool want_run = want.role == ROLE_RECEIVER;
        if (s_failed && (!want_run || !same_radio(&want, &s_failed_cfg))) {
            s_failed = false;                   // the settings moved on: the next start is a new attempt
        }
        if (s_running && (!want_run || !same_radio(&want, &s_applied))) {
            stop_radio();
        }
        if (want_run && !s_running && !s_failed) {
            if (!start_radio(&want)) {
                s_failed = true;
                s_failed_cfg = want;
            }
        }
        // A notification that came during the work above is kept, so no change is missed.
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    }
}

// Runs in the command task, before the `set` ACK: only wakes the csi task.
static void on_settings_change(const settings_t *s)
{
    (void)s;
    if (s_task != NULL) {
        xTaskNotifyGive(s_task);
    }
}

void csi_init(void)
{
    settings_on_change(on_settings_change);
    BaseType_t ok = xTaskCreate(csi_task, "csi", 6144, NULL, 3, &s_task);
    configASSERT(ok == pdPASS);
    (void)ok;
}
