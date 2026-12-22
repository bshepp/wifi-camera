// Receive-only Wi-Fi: with role=receiver the radio listens on one channel and every
// frame it hears counts in frames_heard. A frame whose source is on the `named` list
// also counts in frames_accepted and leaves the board as one CSI record (src_class 1).
// A frame from any other source leaves nothing: no record, no log line, no address.
// Named records are sent as OUT_AMBIENT: a dropped one is counted in dropped_ambient, never in dropped_rig.
//
// The board never transmits: no connect, no scan, no esp_wifi_80211_tx, no ESP-NOW.
//
// Settings that decide the radio (settings.h): role, band, channel, mode.
//   mode=ht20  802.11b/g/n on a 20 MHz channel (5g: a/n)
//   mode=he20  the same plus 802.11ax, 20 MHz (5g: a/n/ac/ax, the set v6.1.1 documents; VHT CSI stays off)
//   mode=ht40  802.11b/g/n (5g: a/n), 40 MHz. Which secondary channel goes with the primary is settings.h's
//     settings_ht40_partner (one rule for `set` and for the radio):
//     2g: channels 1 to 7 take the secondary ABOVE (primary + 4), channels 8 to 11 take it
//         BELOW (primary - 4), so the 40 MHz block always lies inside channels 1 to 13.
//     5g: 36, 44, 149, 157 take ABOVE; 40, 48, 153, 161 take BELOW. The radio fixes this itself on
//         5 GHz and ignores what is passed. 165 has no 40 MHz partner: `set` refuses ht40 on 165 (ACK 2,
//         nothing saved), and a stored set that has it is treated as any invalid stored set is.
// A change of band, channel or mode while receiving stops the radio and starts it again; a change of
// `named` alone takes effect at the next frame without touching the radio.
//
// Reception is started and stopped by a task of csi's own (low priority), never inside the `set`
// command: starting Wi-Fi (PHY calibration) takes longer than a host waits for an ACK. `set`
// answers at once; frames_heard rises some seconds later. At boot the same task applies the stored
// settings, so a board whose stored role is `receiver` listens by itself.
//
// If the radio refuses a step, Wi-Fi is stopped, one LOG record (level 1) names the call and its error,
// and the board stays up. Nothing is retried until the settings change again. A refusal of the one-time set-up
// (esp_wifi_set_storage, esp_wifi_set_mode) is retried at the next start, which repeats only the step that failed.
#pragma once

// Registers the change callback and starts the task. After settings_init, before cmd_init.
void csi_init(void);
