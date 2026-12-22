// CSI rig firmware. Task 13 state: the link, the framing, HELLO, STATUS, the
// settings, the core commands, the test pattern and a receive-only radio. The board does not transmit anything over the air.

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#include "cmd.h"
#include "csi.h"
#include "link.h"
#include "out.h"
#include "pattern.h"
#include "proto.h"
#include "settings.h"
#include "status.h"

// The record port carries records and nothing else. A build whose log text
// would land on it is refused here, not found later as garbage in a capture.
#if CONFIG_CSI_RIG_LINK_USB_SERIAL_JTAG
#if CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG || CONFIG_ESP_CONSOLE_SECONDARY_USB_SERIAL_JTAG
#error "records go on the chip's USB port, so the console (and the secondary console) must not"
#endif
#define LINK_NAME "the chip's USB port"
#elif CONFIG_CSI_RIG_LINK_UART
#if CONFIG_ESP_CONSOLE_UART
#error "records go on UART0, so the console must be on the chip's USB port (build with sdkconfig.uart)"
#endif
#define LINK_NAME "UART0"
#else
#error "no record port chosen (CSI_RIG_LINK)"
#endif

static const char *TAG = "csi_rig";

static int cmd_hello(const char *args, char *msg, size_t cap)
{
    (void)args;
    if (!status_send_hello()) {
        snprintf(msg, cap, "HELLO not queued");
        return ACK_BUSY;
    }
    if (!settings_send()) {
        snprintf(msg, cap, "SETTINGS not queued");
        return ACK_BUSY;
    }
    return ACK_OK;
}

static int cmd_ping(const char *args, char *msg, size_t cap)
{
    (void)args;
    snprintf(msg, cap, "pong");
    return ACK_OK;
}

static int cmd_status(const char *args, char *msg, size_t cap)
{
    (void)args;
    if (!status_send_now()) {
        snprintf(msg, cap, "STATUS not queued");
        return ACK_BUSY;
    }
    return ACK_OK;
}

// Both waits are bounds, not delays: a reboot command must not be able to hang
// the board when no host is reading, so when they run out it restarts anyway.
#define REBOOT_FLUSH_TICKS pdMS_TO_TICKS(2000)

// Runs at a lower priority than the command task, so on this single core it
// starts only once the command task has queued the ACK and gone back to waiting.
static void reboot_task(void *arg)
{
    (void)arg;
    out_flush(REBOOT_FLUSH_TICKS);      // everything queued, the ACK included, has left the board
    esp_restart();
}

static int cmd_reboot(const char *args, char *msg, size_t cap)
{
    (void)args;
    static bool requested;
    if (requested) {
        snprintf(msg, cap, "already rebooting");
        return ACK_BUSY;
    }
    if (xTaskCreate(reboot_task, "reboot", 3072, NULL, 4, NULL) != pdPASS) {
        snprintf(msg, cap, "could not schedule the reboot");
        return ACK_BUSY;
    }
    requested = true;
    pattern_stop();     // pattern records would keep the out ring from emptying, and a restart could cut one
    snprintf(msg, cap, "rebooting");
    return ACK_OK;
}

// proto_crc32("123456789") is the standard check value of zlib's CRC-32.
static bool selftest_passes(void)
{
    return proto_crc32((const uint8_t *)"123456789", 9) == 0xCBF43926u && pattern_selftest();
}

static void selftest_failed_forever(void)
{
    static const char text[] = "\x01selftest failed";      // level 1 (error), then the text
    for (;;) {
        out_send(T_LOG, text, sizeof text - 1, OUT_CONTROL);
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

void app_main(void)
{
    link_init();
    out_init();
    status_init();
    if (!selftest_passes()) {
        // Framing cannot be trusted, so no command is registered; the board only reports this.
        ESP_LOGE(TAG, "self-test failed: CRC-32 or the test pattern is wrong");
        cmd_init();
        selftest_failed_forever();
    }
    settings_init();                    // registers get and set
    cmd_register("hello", cmd_hello);
    cmd_register("ping", cmd_ping);
    cmd_register("status", cmd_status);
    cmd_register("reboot", cmd_reboot);
    pattern_init();                     // registers pattern
    csi_init();                         // the radio follows the settings; before cmd_init, so no change is missed
    cmd_init();
    status_send_hello();
    settings_send();
    ESP_LOGI(TAG, "csi_rig: up, records go on %s", LINK_NAME);
}
