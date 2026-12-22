// The board's settings: held in flash, changed with `set`, read with `get`,
// reported in SETTINGS records. Nothing here acts on a setting; the radio
// code of a later task reads them with settings_get and settings_on_change.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

typedef enum { ROLE_IDLE, ROLE_RECEIVER } role_t;
typedef enum { BAND_2G, BAND_5G } band_t;
typedef enum { MODE_HT20, MODE_HT40, MODE_HE20 } phy_mode_t;

#define SETTINGS_MAX_NAMED 4

typedef struct {
    role_t role;
    band_t band;
    uint8_t channel;
    phy_mode_t mode;
    uint8_t named[SETTINGS_MAX_NAMED][6];
    uint8_t n_named;
} settings_t;

// The one rule for 40 MHz (mode=ht40), used by settings_valid and by the radio code so they cannot drift apart:
// false if the channel has no 40 MHz partner (5 GHz channel 165; a channel the band does not have), else true
// with *above set to whether the secondary channel lies above the primary (true) or below it (false).
//   2g: channels 1 to 7 take the secondary ABOVE (primary + 4), channels 8 to 11 BELOW (primary - 4).
//   5g: 36, 44, 149, 157 take ABOVE; 40, 48, 153, 161 take BELOW.
bool settings_ht40_partner(band_t band, uint8_t channel, bool *above);

// Loads the settings from flash, or takes the defaults when flash holds
// nothing usable (nothing, another layout, damaged data). Registers the
// commands `get` and `set`, so it comes before cmd_init. Call it once.
void settings_init(void);

// The current settings, as a pointer. Only for a read that finishes at once:
// the pointer is good until three further changes have been made, and after
// that the memory is reused. Never keep it, and never hold it while waiting.
const settings_t *settings_get(void);

// Fills *out with one whole, accepted set of settings. No limit on how long
// the caller then keeps *out or how many changes happen meanwhile. Never
// blocks and takes no lock (it can be called from a change callback or any
// task); it re-copies only if three or more changes were published during
// the copy, so at worst it repeats as often as changes arrive.
// Code in another task that needs the settings over time keeps its own copy,
// refreshed by a change callback or by settings_copy; it does not keep the
// pointer from settings_get.
void settings_copy(settings_t *out);

// Sets one key; the whole result is checked first. ESP_ERR_INVALID_ARG leaves
// everything unchanged. Saves to flash and notifies, but sends no record.
// Changes come from one task only, the command task (the `set` command). With
// a second writer task the order of the callbacks would no longer be
// guaranteed to match the order of the changes.
esp_err_t settings_set_kv(const char *key, const char *value);

// Writes "role=idle;band=2g;channel=6;mode=ht20;named=" (named MACs joined
// by commas) to out, like snprintf: returns the length the text has, which is
// at least cap if it was cut.
size_t settings_format(char *out, size_t cap);

// Queues a SETTINGS record with the current settings. False if it could not be queued.
bool settings_send(void);

// A callback runs after an accepted change that altered the settings (not for
// a set that left them as they were), in the task that made the change (the
// command task), after the settings lock is released and before the `set`
// command's SETTINGS record and ACK are sent. It gets a pointer to a private
// copy of the set that this change published, valid during the call.
// It may read (settings_get, settings_copy, settings_format); it must not call
// settings_set_kv; it should be quick, since the command task waits for it.
// Register callbacks at start-up, before the first change. At most
// SETTINGS_MAX_CALLBACKS (4) can be registered.
typedef void (*settings_cb_t)(const settings_t *);
void settings_on_change(settings_cb_t cb);
