#include "status.h"

#include <string.h>

#include "driver/temperature_sensor.h"
#include "esp_app_desc.h"
#include "esp_chip_info.h"
#include "esp_flash.h"
#include "esp_idf_version.h"
#include "esp_mac.h"
#include "esp_psram.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "out.h"
#include "proto.h"

#define MB (1024u * 1024u)
#define TEMP_UNKNOWN INT16_MIN

counters_t g_counters;

static proto_hello_t s_hello;
static temperature_sensor_handle_t s_tsens;

static int16_t read_temp_c_x100(void)
{
    float celsius;
    if (s_tsens == NULL || temperature_sensor_get_celsius(s_tsens, &celsius) != ESP_OK) {
        return TEMP_UNKNOWN;
    }
    return (int16_t)(celsius * 100.0f + (celsius < 0 ? -0.5f : 0.5f));
}

static void fill_hello(void)
{
    esp_chip_info_t chip;
    esp_chip_info(&chip);
    uint32_t flash_bytes = 0;
    esp_flash_get_physical_size(NULL, &flash_bytes);
    char sha[9] = "";
    esp_app_get_elf_sha256(sha, sizeof sha);     // 8 hex characters: the first 4 bytes of the ELF's SHA-256

    memset(&s_hello, 0, sizeof s_hello);
    // The factory base MAC, from the eFuse. esp_base_mac_addr_get() is documented as 6 bytes, but the
    // underlying eFuse reader can write 8 (EUI-64) on chips with 802.15.4, so it gets room for 8.
    uint8_t base_mac[8] = {0};
    esp_base_mac_addr_get(base_mac);
    memcpy(s_hello.mac, base_mac, sizeof s_hello.mac);
    s_hello.proto_version = PROTO_VERSION;
    s_hello.chip_model = (uint8_t)chip.model;
    s_hello.chip_rev = chip.revision;
    s_hello.flash_mb = (uint8_t)(flash_bytes / MB);
    s_hello.psram_mb = (uint8_t)(esp_psram_get_size() / MB);
    s_hello.fw_version = FW_VERSION;
    memcpy(s_hello.build, sha, sizeof s_hello.build);       // exactly 8 characters, no NUL needed
    const char *idf = esp_get_idf_version();
    memcpy(s_hello.idf_version, idf, strnlen(idf, sizeof s_hello.idf_version));
    s_hello.boot_id = esp_random();
}

bool status_send_hello(void)
{
    return out_send(T_HELLO, &s_hello, sizeof s_hello, OUT_CONTROL);
}

bool status_send_now(void)
{
    int64_t now = esp_timer_get_time();
    proto_status_t st = {
        .device_time_us = (uint64_t)now,
        .uptime_s = (uint32_t)(now / 1000000),
        .frames_heard = g_counters.frames_heard,
        .frames_accepted = g_counters.frames_accepted,
        .records_sent = g_counters.records_sent,
        .dropped_rig = g_counters.dropped_rig,
        .dropped_ambient = g_counters.dropped_ambient,
        .queue_high_water = g_counters.queue_high_water,
        .free_heap = esp_get_free_heap_size(),
        .temp_c_x100 = read_temp_c_x100(),
        .pattern_sent = g_counters.pattern_sent,
    };
    return out_send(T_STATUS, &st, sizeof st, OUT_CONTROL);
}

static void status_task(void *arg)
{
    (void)arg;
    TickType_t last = xTaskGetTickCount();
    for (;;) {
        vTaskDelayUntil(&last, pdMS_TO_TICKS(1000));
        status_send_now();
    }
}

void status_init(void)
{
    fill_hello();
    temperature_sensor_config_t cfg = TEMPERATURE_SENSOR_CONFIG_DEFAULT(10, 80);
    if (temperature_sensor_install(&cfg, &s_tsens) != ESP_OK || temperature_sensor_enable(s_tsens) != ESP_OK) {
        s_tsens = NULL;     // STATUS then carries TEMP_UNKNOWN
    }
    xTaskCreate(status_task, "status", 4096, NULL, 4, NULL);
}
