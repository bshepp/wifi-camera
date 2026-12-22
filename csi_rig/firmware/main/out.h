// Everything the board sends goes through here, as whole records, into one
// ring buffer that a single writer task empties onto the link.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "freertos/FreeRTOS.h"

typedef enum { OUT_CONTROL, OUT_RIG, OUT_AMBIENT } out_class_t;

void out_init(void);

// Queue one record. OUT_RIG and OUT_AMBIENT never wait: if the buffer has no
// room the record is dropped and dropped_rig or dropped_ambient goes up by
// one. OUT_CONTROL waits up to 100 ms and then gives up without counting
// (there is no counter for it; the caller sees false).
// Returns false if the record was not queued.
bool out_send(uint8_t type, const void *payload, uint16_t len, out_class_t cls);

// The same for a payload given as a header and a body, joined into one record.
// Callable from tasks only; may block for the time another task takes to encode one record.
bool out_send2(uint8_t type, const void *hdr, uint16_t hdr_len, const void *body, uint16_t body_len,
               out_class_t cls);

// Wait until everything queued has been taken by the link and the link reports
// it transmitted, for at most `wait` ticks in all. False if the wait ran out
// (for example because no host is reading).
bool out_flush(TickType_t wait);
