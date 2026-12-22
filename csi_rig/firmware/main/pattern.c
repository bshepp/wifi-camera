#include "pattern.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_check.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "cmd.h"
#include "out.h"
#include "proto.h"
#include "status.h"

// Below the command task, the out writer (5) and the STATUS task (4): at any load they all still run.
#define PATTERN_TASK_PRIORITY 3

// s_lock guards everything below it. The task holds it for one attempt at a time and never waits
// inside (out_send2 for OUT_RIG does not wait), so start and stop wait for at most one attempt.
static SemaphoreHandle_t s_lock;
static esp_timer_handle_t s_timer;
static TaskHandle_t s_task;
static bool s_running;
static uint16_t s_size;
static uint32_t s_counter;
static uint8_t s_data[PATTERN_MAX_SIZE];

void pattern_fill(uint32_t counter, uint8_t *out, size_t n)
{
    uint32_t base = counter * 0x9E3779B1u + 0x165667B1u;
    for (size_t i = 0; i < n; i++) {
        uint32_t x = base + (uint32_t)i * 0x85EBCA6Bu;
        x ^= x >> 15;
        x *= 0x2C1B3C6Du;
        x ^= x >> 12;
        x *= 0x297A2D39u;
        x ^= x >> 15;
        out[i] = (uint8_t)x;
    }
}

bool pattern_selftest(void)
{
    static const struct {
        uint32_t counter;
        uint8_t n;
        uint8_t want[16];
    } vectors[] = {
        {0, 8, {0x53, 0xcb, 0x3d, 0xd9, 0xdf, 0x42, 0xed, 0x56}},
        {1, 8, {0x92, 0xa2, 0x5a, 0x95, 0x23, 0x0e, 0x20, 0xdf}},
        {4294967295u, 4, {0x90, 0x1c, 0x65, 0x80}},
        {12345, 16, {0x93, 0x01, 0xba, 0x97, 0x4b, 0xef, 0x7b, 0x82, 0x91, 0x02, 0x64, 0xfa, 0x8d, 0xeb, 0x9f, 0xf6}},
    };
    for (size_t v = 0; v < sizeof vectors / sizeof vectors[0]; v++) {
        uint8_t got[16];
        pattern_fill(vectors[v].counter, got, vectors[v].n);
        if (memcmp(got, vectors[v].want, vectors[v].n) != 0) {
            return false;
        }
    }
    return true;
}

// One tick of the timer is one notification; the task takes them all at once, so a wake-up that
// stands for three ticks makes three attempts.
static void on_tick(void *arg)
{
    (void)arg;
    xTaskNotifyGive(s_task);
}

static void attempt(void)
{
    proto_pattern_hdr_t hdr = {.counter = s_counter++, .device_time_us = (uint64_t)esp_timer_get_time()};
    pattern_fill(hdr.counter, s_data, s_size);
    __atomic_add_fetch(&g_counters.pattern_sent, 1, __ATOMIC_RELAXED);
    out_send2(T_PATTERN, &hdr, sizeof hdr, s_data, s_size, OUT_RIG);        // dropped and counted if no room
}

static void pattern_task(void *arg)
{
    (void)arg;
    for (;;) {
        uint32_t ticks = ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        while (ticks > 0) {
            xSemaphoreTake(s_lock, portMAX_DELAY);
            bool running = s_running;
            if (running) {
                attempt();
            }
            xSemaphoreGive(s_lock);
            if (!running) {
                break;          // stopped: ticks that were still waiting belong to the old run
            }
            ticks--;
        }
    }
}

esp_err_t pattern_start(uint16_t size, uint16_t rate_hz)
{
    if (size < 1 || size > PATTERN_MAX_SIZE || rate_hz < 1 || rate_hz > PATTERN_MAX_RATE_HZ) {
        return ESP_ERR_INVALID_ARG;
    }
    esp_err_t err = ESP_OK;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_running) {
        err = ESP_ERR_INVALID_STATE;
    } else {
        s_size = size;
        s_counter = 0;
        ulTaskNotifyValueClear(s_task, UINT32_MAX);         // ticks left over from an earlier run
        err = esp_timer_start_periodic(s_timer, 1000000u / rate_hz);
        s_running = err == ESP_OK;
    }
    xSemaphoreGive(s_lock);
    return err;
}

void pattern_stop(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);      // the task is between attempts: none is half built
    if (s_running) {
        esp_timer_stop(s_timer);
        s_running = false;
    }
    xSemaphoreGive(s_lock);
}

// Parses "<key>=<decimal>" and returns false unless it is exactly that.
static bool parse_value(const char *tok, const char *key, long *out)
{
    size_t k = strlen(key);
    if (strncmp(tok, key, k) != 0 || tok[k] != '=') {
        return false;
    }
    char *end;
    *out = strtol(tok + k + 1, &end, 10);
    return end != tok + k + 1 && *end == '\0';
}

static int cmd_pattern(const char *args, char *msg, size_t cap)
{
    if (strcmp(args, "stop") == 0) {
        pattern_stop();
        return ACK_OK;
    }
    char line[64];
    if (strncmp(args, "start ", 6) != 0 || strlen(args) >= sizeof line) {
        snprintf(msg, cap, "usage: pattern start size=<1..%d> rate=<1..%d> | pattern stop", PATTERN_MAX_SIZE,
                 PATTERN_MAX_RATE_HZ);
        return ACK_BAD_VALUE;
    }
    strcpy(line, args + 6);
    long size = -1, rate = -1;
    char *save = NULL;
    bool ok = true;
    for (char *tok = strtok_r(line, " ", &save); tok; tok = strtok_r(NULL, " ", &save)) {
        ok = ok && ((size < 0 && parse_value(tok, "size", &size)) || (rate < 0 && parse_value(tok, "rate", &rate)));
    }
    if (!ok || size < 0 || rate < 0) {
        snprintf(msg, cap, "need exactly size=<n> rate=<hz>");
        return ACK_BAD_VALUE;
    }
    if (size < 1 || size > PATTERN_MAX_SIZE || rate < 1 || rate > PATTERN_MAX_RATE_HZ) {
        snprintf(msg, cap, "size must be 1..%d and rate 1..%d", PATTERN_MAX_SIZE, PATTERN_MAX_RATE_HZ);
        return ACK_BAD_VALUE;
    }
    esp_err_t err = pattern_start((uint16_t)size, (uint16_t)rate);
    if (err == ESP_ERR_INVALID_STATE) {
        snprintf(msg, cap, "a pattern is already running");
        return ACK_BUSY;
    }
    if (err != ESP_OK) {
        snprintf(msg, cap, "could not start: %s", esp_err_to_name(err));
        return ACK_BUSY;
    }
    return ACK_OK;
}

void pattern_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_lock ? ESP_OK : ESP_ERR_NO_MEM);
    ESP_ERROR_CHECK(xTaskCreate(pattern_task, "pattern", 4096, NULL, PATTERN_TASK_PRIORITY, &s_task) == pdPASS
                        ? ESP_OK
                        : ESP_ERR_NO_MEM);
    const esp_timer_create_args_t args = {.callback = on_tick, .name = "pattern"};
    ESP_ERROR_CHECK(esp_timer_create(&args, &s_timer));
    cmd_register("pattern", cmd_pattern);
}
