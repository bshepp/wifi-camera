// The test pattern: records of a chosen size at a chosen rate, with content the
// host can recompute, so a soak can tell exactly what the link lost.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#define PATTERN_MAX_SIZE 1012       // PROTO_MAX_PAYLOAD less the 12-byte PATTERN header
#define PATTERN_MAX_RATE_HZ 4000

// Byte i of the data for record `counter`: the formula in csi_rig/testpattern.py.
void pattern_fill(uint32_t counter, uint8_t *out, size_t n);

// Start the stream: one record of `size` data bytes per tick of a 1/rate_hz timer, counter from 0.
// Every tick is one attempt, counted in the counter and in pattern_sent whether or not the record
// fitted in the out ring; a record that did not fit is dropped and counted in dropped_rig.
// ESP_ERR_INVALID_ARG for size not in 1..1012 or rate not in 1..4000, ESP_ERR_INVALID_STATE if running.
esp_err_t pattern_start(uint16_t size, uint16_t rate_hz);

// Stop the stream. When it returns, no record of the run is being built or will be: whatever was
// queued is still sent. Does nothing if no pattern runs. Call from a task, not an ISR.
void pattern_stop(void);

// Creates the timer and the task and registers the `pattern` command. Before cmd_init.
void pattern_init(void);

// The known answers of the formula; true if all four match.
bool pattern_selftest(void);
