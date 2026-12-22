// What the board says about itself: the counters, the STATUS record once a
// second, and the HELLO record.
#pragma once

#include <stdint.h>

// queue_high_water: the most bytes of record data (headers and CRCs included)
// that have waited in the out ring at one time since boot, saturating at 65535.
typedef struct {
    uint32_t frames_heard, frames_accepted, records_sent, dropped_rig, dropped_ambient, pattern_sent;
    uint16_t queue_high_water;
} counters_t;

extern counters_t g_counters;

#define FW_VERSION 0x00010000u

void status_init(void);         // reads the chip, picks this boot's boot_id, starts the 1 Hz STATUS task
bool status_send_now(void);     // one STATUS record, queued at once; false if it could not be queued
bool status_send_hello(void);   // one HELLO record, queued at once; false if it could not be queued. boot_id is the same all boot
