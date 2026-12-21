#include "proto.h"

#include <string.h>

uint32_t proto_crc32(const uint8_t *data, size_t len)
{
    // Reflected polynomial 0xEDB88320, one nibble at a time: a 16-entry table.
    static const uint32_t table[16] = {
        0x00000000, 0x1DB71064, 0x3B6E20C8, 0x26D930AC, 0x76DC4190, 0x6B6B51F4, 0x4DB26158, 0x5005713C,
        0xEDB88320, 0xF00F9344, 0xD6D6A3E8, 0xCB61B38C, 0x9B64C2B0, 0x86D3D2D4, 0xA00AE278, 0xBDBDF21C,
    };
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        crc = (crc >> 4) ^ table[crc & 0x0F];
        crc = (crc >> 4) ^ table[crc & 0x0F];
    }
    return ~crc;
}

size_t proto_encode2(uint8_t type, const void *hdr, uint16_t hdr_len, const void *body,
                     uint16_t body_len, uint8_t *out, size_t cap)
{
    size_t payload = (size_t)hdr_len + body_len;
    if (payload > PROTO_MAX_PAYLOAD || PROTO_OVERHEAD + payload > cap) {
        return 0;
    }
    out[0] = PROTO_SYNC0;
    out[1] = PROTO_SYNC1;
    out[2] = type;
    out[3] = PROTO_VERSION;
    out[4] = (uint8_t)(payload & 0xFF);
    out[5] = (uint8_t)(payload >> 8);
    if (hdr_len) {
        memcpy(out + PROTO_HEADER_LEN, hdr, hdr_len);
    }
    if (body_len) {
        memcpy(out + PROTO_HEADER_LEN + hdr_len, body, body_len);
    }
    uint32_t crc = proto_crc32(out + 2, 4 + payload);   // type, version, length, payload
    uint8_t *tail = out + PROTO_HEADER_LEN + payload;
    for (int i = 0; i < 4; i++) {
        tail[i] = (uint8_t)(crc >> (8 * i));
    }
    return PROTO_OVERHEAD + payload;
}

size_t proto_encode(uint8_t type, const void *payload, uint16_t len, uint8_t *out, size_t cap)
{
    return proto_encode2(type, payload, len, NULL, 0, out, cap);
}
