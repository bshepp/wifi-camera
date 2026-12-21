// The record port: whichever port the CSI_RIG_LINK choice names. Bytes only;
// the framing is above it.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "freertos/FreeRTOS.h"

void link_init(void);

// Queue one whole record for the host, waiting up to `wait` ticks for room.
// The whole record or nothing: on false, no byte of it has been queued.
// rec/len is at most PROTO_MAX_RECORD. Safe from any task.
bool link_send(const uint8_t *rec, size_t len, TickType_t wait);

// Read up to cap bytes, waiting up to `wait` ticks for the first. Returns the
// count, 0 if none arrived.
int link_recv(uint8_t *buf, size_t cap, TickType_t wait);

// Wait until what link_send has queued has gone out on the wire, at most `wait`
// ticks. False if it had not by then.
bool link_flush(TickType_t wait);
