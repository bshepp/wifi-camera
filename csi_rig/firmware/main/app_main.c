// CSI rig firmware. Task 9 state: the project builds, logs one line and idles.

#include "esp_log.h"
#include "sdkconfig.h"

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

void app_main(void)
{
    ESP_LOGI(TAG, "csi_rig: project skeleton, no records yet; they will go on %s", LINK_NAME);
    // Returning ends the main task. The system idles.
}
