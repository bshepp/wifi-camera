#include "link.h"

#include "freertos/semphr.h"
#include "sdkconfig.h"

#include "proto.h"

// Both variants queue into the driver's own transmit ring buffer, which is
// emptied by an interrupt, and neither driver can be trusted to refuse a
// record cleanly when the ring is short of room, so link_send decides itself:
//   - one mutex means one sender at a time, so the free space it reads can
//     only grow before it writes;
//   - it writes only when the record fits in the free space, so the driver's
//     write never has to wait and cannot stop half way;
//   - otherwise it waits for room until its deadline and then returns false
//     with nothing queued.
// The caller keeps the record and decides what to do (out.c retries it).

#define TX_BUFFER_BYTES 8192    // must stay well above PROTO_MAX_RECORD
#define RX_BUFFER_BYTES 2048

_Static_assert(TX_BUFFER_BYTES >= 2 * PROTO_MAX_RECORD, "a record must always fit in an empty ring");

static SemaphoreHandle_t s_send_mutex;

#if CONFIG_CSI_RIG_LINK_USB_SERIAL_JTAG

#include "driver/usb_serial_jtag.h"
#include "esp_err.h"

// usb_serial_jtag_write_bytes() hands the whole buffer to one ring-buffer
// send (v6.1.1, usb_serial_jtag.c): it queues all of it or none, and returns
// 0 on a timeout. The driver gives no way to ask for free space, so link_send
// writes with the caller's wait and checks that the answer is all or nothing.
// The driver is the project's copy in components/esp_driver_usb_serial_jtag:
// it sends at most 63 bytes a packet, so Windows cannot lose part of a
// transfer when it stops reading (TOOLCHAIN.md, "Where v6.1.1 differs").

void link_init(void)
{
    s_send_mutex = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_send_mutex ? ESP_OK : ESP_ERR_NO_MEM);
    usb_serial_jtag_driver_config_t cfg = {
        .tx_buffer_size = TX_BUFFER_BYTES,
        .rx_buffer_size = RX_BUFFER_BYTES,
    };
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&cfg));
}

bool link_send(const uint8_t *rec, size_t len, TickType_t wait)
{
    if (len == 0 || len > PROTO_MAX_RECORD) {
        return false;
    }
    TickType_t start = xTaskGetTickCount();
    if (xSemaphoreTake(s_send_mutex, wait) != pdTRUE) {
        return false;
    }
    TickType_t left = wait - (xTaskGetTickCount() - start);
    int n = usb_serial_jtag_write_bytes(rec, len, left);
    xSemaphoreGive(s_send_mutex);
    if (n == (int)len) {
        return true;
    }
    // A short write would mean the driver split a record. v6.1.1 cannot, so
    // this is a defect, not a path to handle: stop rather than put half a
    // record on the wire and carry on.
    configASSERT(n == 0);
    return false;
}

int link_recv(uint8_t *buf, size_t cap, TickType_t wait)
{
    return usb_serial_jtag_read_bytes(buf, cap, wait);
}

bool link_flush(TickType_t wait)
{
    return usb_serial_jtag_wait_tx_done(wait) == ESP_OK;
}

#elif CONFIG_CSI_RIG_LINK_UART

#include "driver/uart.h"
#include "esp_err.h"

#define LINK_UART UART_NUM_0
#define LINK_BAUD 3000000

// uart_write_bytes() waits for ever for room and writes in pieces, so it is
// called only once uart_get_tx_buffer_free_size() says the whole record fits.
// With the mutex held the free space cannot shrink, so the write never waits.

void link_init(void)
{
    s_send_mutex = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_send_mutex ? ESP_OK : ESP_ERR_NO_MEM);
    uart_config_t cfg = {
        .baud_rate = LINK_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_driver_install(LINK_UART, RX_BUFFER_BYTES, TX_BUFFER_BYTES, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(LINK_UART, &cfg));
    ESP_ERROR_CHECK(uart_set_pin(LINK_UART, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE,
                                 UART_PIN_NO_CHANGE));
}

bool link_send(const uint8_t *rec, size_t len, TickType_t wait)
{
    if (len == 0 || len > PROTO_MAX_RECORD) {
        return false;
    }
    TickType_t start = xTaskGetTickCount();
    if (xSemaphoreTake(s_send_mutex, wait) != pdTRUE) {
        return false;
    }
    bool sent = false;
    for (;;) {
        size_t free_bytes = 0;
        if (uart_get_tx_buffer_free_size(LINK_UART, &free_bytes) != ESP_OK) {
            break;
        }
        if (free_bytes >= len) {
            int n = uart_write_bytes(LINK_UART, rec, len);
            configASSERT(n == (int)len);    // see the note above: a short write is a defect
            sent = true;
            break;
        }
        if (xTaskGetTickCount() - start >= wait) {
            break;
        }
        vTaskDelay(1);
    }
    xSemaphoreGive(s_send_mutex);
    return sent;
}

// Returns what has arrived, like the USB variant: uart_read_bytes() (v6.1.1) waits until all `length` bytes have
// arrived or the wait ends, so a 15-byte command would sit in the driver until about a kilobyte more came. So wait
// for one byte only, then take what is already buffered, without waiting, and never more than `cap`.
// This path was fixed by reading the vendor's code and has never been run (the bridge port has no cable).
int link_recv(uint8_t *buf, size_t cap, TickType_t wait)
{
    if (cap == 0) {
        return 0;
    }
    int n = uart_read_bytes(LINK_UART, buf, 1, wait);
    if (n <= 0) {
        return 0;
    }
    size_t buffered = 0;
    if (cap > 1 && uart_get_buffered_data_len(LINK_UART, &buffered) == ESP_OK && buffered > 0) {
        size_t more = buffered < cap - 1 ? buffered : cap - 1;
        int m = uart_read_bytes(LINK_UART, buf + 1, (uint32_t)more, 0);
        if (m > 0) {
            n += m;
        }
    }
    return n;
}

bool link_flush(TickType_t wait)
{
    return uart_wait_tx_done(LINK_UART, wait) == ESP_OK;
}

#else
#error "no record port chosen (CSI_RIG_LINK)"
#endif
