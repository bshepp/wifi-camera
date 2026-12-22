#include "out.h"

#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/ringbuf.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "link.h"
#include "proto.h"
#include "status.h"

#define RING_BYTES (64 * 1024)
#define CONTROL_WAIT_MS 100
#define LINK_WAIT_MS 100

static RingbufHandle_t s_ring;
// s_build_mutex: only one producer at a time between acquire and complete. s_room: given by the writer
// whenever it frees ring space, so a control record that found the ring full can try again at once.
static SemaphoreHandle_t s_build_mutex;
static SemaphoreHandle_t s_room;
// Set by out_close; read and written only while holding s_build_mutex.
static bool s_closed;

static void count_drop(out_class_t cls)
{
    if (cls == OUT_RIG) {
        __atomic_add_fetch(&g_counters.dropped_rig, 1, __ATOMIC_RELAXED);
    } else if (cls == OUT_AMBIENT) {
        __atomic_add_fetch(&g_counters.dropped_ambient, 1, __ATOMIC_RELAXED);
    }
}

// Bytes of record data waiting in the ring (queued, not yet taken by the link).
// Kept here because the ring's own free-space call does not give total free
// space: on a NOSPLIT ring it is the largest item that fits.
static uint32_t s_in_flight;

static void note_queued(size_t bytes)
{
    uint32_t now = __atomic_add_fetch(&s_in_flight, (uint32_t)bytes, __ATOMIC_RELAXED);
    uint16_t level = now > UINT16_MAX ? UINT16_MAX : (uint16_t)now;
    uint16_t seen = __atomic_load_n(&g_counters.queue_high_water, __ATOMIC_RELAXED);
    while (level > seen &&
           !__atomic_compare_exchange_n(&g_counters.queue_high_water, &seen, level, false, __ATOMIC_RELAXED,
                                        __ATOMIC_RELAXED)) {
    }
}

bool out_send2(uint8_t type, const void *hdr, uint16_t hdr_len, const void *body, uint16_t body_len,
               out_class_t cls)
{
    size_t total = PROTO_OVERHEAD + (size_t)hdr_len + body_len;
    if (total > PROTO_MAX_RECORD) {
        count_drop(cls);
        return false;
    }
    TickType_t wait = cls == OUT_CONTROL ? pdMS_TO_TICKS(CONTROL_WAIT_MS) : 0;
    TickType_t start = xTaskGetTickCount();
    bool waited = false;
    // The record is built in place in the ring, and only one task at a time may be between acquire and
    // complete. On a NOSPLIT ring the vendor code does not keep an unfinished item hidden from the reader:
    // when a later item is completed, xRingbufferSendComplete (prvSendItemDoneNoSplit) moves the write
    // pointer past a wrap-around dummy to the head of the buffer, and xRingbufferReceive
    // (prvCheckItemAvail, prvGetItemDefault) then returns the item there without checking that it is
    // written. With two producers the writer could send a record its producer is still encoding.
    // Nothing waits for room while holding the mutex: the acquire never waits, and a producer that found
    // the ring full releases the mutex and sleeps on s_room instead. A later producer (the CSI path) must
    // never wait behind a control record's CONTROL_WAIT_MS; it waits only for another task's one encode.
    for (;;) {
        xSemaphoreTake(s_build_mutex, portMAX_DELAY);
        if (s_closed) {
            // Tested here, in the region the mutex guards: out_close cannot return while a producer is between
            // acquire and complete, and one that comes after it, or that slept on s_room, finds this and leaves.
            xSemaphoreGive(s_build_mutex);
            count_drop(cls);
            return false;
        }
        void *item = NULL;
        bool got = xRingbufferSendAcquire(s_ring, &item, total, 0) == pdTRUE;
        if (got) {
            proto_encode2(type, hdr, hdr_len, body, body_len, item, total);
            note_queued(total);     // before Complete: the writer cannot subtract what is not yet added
            xRingbufferSendComplete(s_ring, item);
        }
        xSemaphoreGive(s_build_mutex);
        if (got) {
            if (waited) {
                xSemaphoreGive(s_room);     // pass the wake-up on: another waiter may fit too
            }
            return true;
        }
        TickType_t used = xTaskGetTickCount() - start;
        if (used >= wait) {
            count_drop(cls);
            return false;
        }
        waited = true;
        xSemaphoreTake(s_room, wait - used);    // result ignored: the loop tries again and checks the time
    }
}

void out_close(void)
{
    // The mutex is held only for the flag, so a producer (the Wi-Fi task included) waits no longer for this than
    // it waits for another producer's one encode. Taking it means no task is between acquire and complete.
    xSemaphoreTake(s_build_mutex, portMAX_DELAY);
    s_closed = true;
    xSemaphoreGive(s_build_mutex);
}

bool out_send(uint8_t type, const void *payload, uint16_t len, out_class_t cls)
{
    return out_send2(type, payload, len, NULL, 0, cls);
}

static void writer_task(void *arg)
{
    (void)arg;
    for (;;) {
        size_t len = 0;
        void *rec = xRingbufferReceive(s_ring, &len, portMAX_DELAY);
        if (rec == NULL) {
            continue;
        }
        // Keep the record in the ring until the link has taken all of it. While
        // nobody reads the port this loop waits here, the ring fills, and the
        // producers drop and count: loss is at the ring, never inside a record.
        while (!link_send(rec, len, pdMS_TO_TICKS(LINK_WAIT_MS))) {
        }
        vRingbufferReturnItem(s_ring, rec);
        __atomic_sub_fetch(&s_in_flight, (uint32_t)len, __ATOMIC_RELAXED);
        __atomic_add_fetch(&g_counters.records_sent, 1, __ATOMIC_RELAXED);
        xSemaphoreGive(s_room);
    }
}

bool out_flush(TickType_t wait)
{
    TickType_t start = xTaskGetTickCount();
    while (__atomic_load_n(&s_in_flight, __ATOMIC_RELAXED) != 0) {
        if (xTaskGetTickCount() - start >= wait) {
            return false;
        }
        vTaskDelay(1);
    }
    TickType_t used = xTaskGetTickCount() - start;
    return link_flush(used < wait ? wait - used : 0);
}

void out_init(void)
{
    s_ring = xRingbufferCreate(RING_BYTES, RINGBUF_TYPE_NOSPLIT);
    ESP_ERROR_CHECK(s_ring ? ESP_OK : ESP_ERR_NO_MEM);
    s_build_mutex = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_build_mutex ? ESP_OK : ESP_ERR_NO_MEM);
    s_room = xSemaphoreCreateBinary();
    ESP_ERROR_CHECK(s_room ? ESP_OK : ESP_ERR_NO_MEM);
    BaseType_t ok = xTaskCreate(writer_task, "out_writer", 4096, NULL, 5, NULL);
    ESP_ERROR_CHECK(ok == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
}
