// Wire format, version 1. csi_rig/protocol.py is the source of truth; every
// struct here is checked against its size there.
#pragma once

#include <stddef.h>
#include <stdint.h>

#define PROTO_SYNC0 0xC5
#define PROTO_SYNC1 0x1D
#define PROTO_VERSION 1
#define PROTO_MAX_PAYLOAD 1024
#define PROTO_HEADER_LEN 6    // sync 2, type 1, version 1, length 2
#define PROTO_CRC_LEN 4
#define PROTO_OVERHEAD (PROTO_HEADER_LEN + PROTO_CRC_LEN)
#define PROTO_MAX_RECORD (PROTO_OVERHEAD + PROTO_MAX_PAYLOAD)

#define T_HELLO 0x01
#define T_STATUS 0x02
#define T_SETTINGS 0x03
#define T_LOG 0x04
#define T_ACK 0x05
#define T_CMD 0x06
#define T_CSI 0x10
#define T_PATTERN 0x20

#define ACK_OK 0
#define ACK_UNKNOWN 1
#define ACK_BAD_VALUE 2
#define ACK_BUSY 3

#define LOG_ERROR 1
#define LOG_WARNING 2
#define LOG_INFO 3

typedef struct __attribute__((packed)) {
    uint8_t mac[6];
    uint8_t proto_version;
    uint8_t chip_model;
    uint16_t chip_rev;      // major * 100 + minor
    uint8_t flash_mb;
    uint8_t psram_mb;
    uint32_t fw_version;
    char build[8];          // ASCII, NUL padded
    char idf_version[16];   // ASCII, NUL padded
    uint32_t boot_id;
} proto_hello_t;
_Static_assert(sizeof(proto_hello_t) == 44, "HELLO is 44 bytes");

typedef struct __attribute__((packed)) {
    uint64_t device_time_us;
    uint32_t uptime_s;
    uint32_t frames_heard;
    uint32_t frames_accepted;
    uint32_t records_sent;
    uint32_t dropped_rig;
    uint32_t dropped_ambient;
    uint16_t queue_high_water;   // peak bytes of record data waiting in the out ring since boot, saturating
    uint32_t free_heap;
    int16_t temp_c_x100;
    uint32_t pattern_sent;
} proto_status_t;
_Static_assert(sizeof(proto_status_t) == 44, "STATUS is 44 bytes");

typedef struct __attribute__((packed)) {
    uint8_t src_class;
    uint8_t flags;
    uint8_t src_id[8];
    uint32_t rx_timestamp_us;
    uint64_t cb_time_us;
    int8_t rssi;
    int8_t noise_floor;
    uint8_t channel;
    uint8_t second;
    uint8_t rate;
    uint8_t bb_format;
    uint16_t sig_len;
    int16_t agc_gain;
    int16_t fft_gain;
    float comp_gain;
    uint32_t tx_seq;
    uint32_t tx_boot_id;
    uint64_t tx_time_us;
    uint16_t csi_len;
} proto_csi_hdr_t;
_Static_assert(sizeof(proto_csi_hdr_t) == 56, "CSI header is 56 bytes");

typedef struct __attribute__((packed)) {
    uint32_t counter;
    uint64_t device_time_us;
} proto_pattern_hdr_t;
_Static_assert(sizeof(proto_pattern_hdr_t) == 12, "PATTERN header is 12 bytes");

// zlib CRC-32.
uint32_t proto_crc32(const uint8_t *data, size_t len);

// Frame one record into out. Returns its length, or 0 if it does not fit in
// cap or the payload is over PROTO_MAX_PAYLOAD.
size_t proto_encode(uint8_t type, const void *payload, uint16_t len, uint8_t *out, size_t cap);

// The same, with the payload given as a header followed by a body (one record).
size_t proto_encode2(uint8_t type, const void *hdr, uint16_t hdr_len, const void *body,
                     uint16_t body_len, uint8_t *out, size_t cap);
