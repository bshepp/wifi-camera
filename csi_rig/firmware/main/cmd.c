#include "cmd.h"

#include <string.h>

#include "esp_check.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "link.h"
#include "out.h"
#include "proto.h"
#include "status.h"

#define MAX_COMMANDS 16
#define LINE_MAX_LEN 255
#define MSG_MAX_LEN 120

static struct {
    const char *name;
    cmd_fn_t fn;
} s_commands[MAX_COMMANDS];
static int s_count;

void cmd_register(const char *name, cmd_fn_t fn)
{
    ESP_ERROR_CHECK(s_count < MAX_COMMANDS ? ESP_OK : ESP_ERR_NO_MEM);
    s_commands[s_count].name = name;
    s_commands[s_count].fn = fn;
    s_count++;
}

static void send_ack(uint16_t seq, int status, const char *text)
{
    uint8_t head[3] = {(uint8_t)(seq & 0xFF), (uint8_t)(seq >> 8), (uint8_t)status};
    out_send2(T_ACK, head, sizeof head, text, (uint16_t)strlen(text), OUT_CONTROL);
}

// One CMD payload: u16 sequence, then the command line.
static void run_command(const uint8_t *payload, size_t len)
{
    if (len < 2) {
        return;     // no sequence number, so nothing to acknowledge
    }
    uint16_t seq = (uint16_t)(payload[0] | (payload[1] << 8));
    size_t line_len = len - 2;
    if (line_len > LINE_MAX_LEN) {
        send_ack(seq, ACK_BAD_VALUE, "command line too long");
        return;
    }
    char line[LINE_MAX_LEN + 1];
    memcpy(line, payload + 2, line_len);
    line[line_len] = '\0';

    char *args = line;
    while (*args && *args != ' ') {
        args++;
    }
    if (*args) {
        *args++ = '\0';
    }
    while (*args == ' ') {
        args++;
    }

    char msg[MSG_MAX_LEN + 1] = "";
    int status = ACK_UNKNOWN;
    strcpy(msg, "unknown command");
    for (int i = 0; i < s_count; i++) {
        if (strcmp(line, s_commands[i].name) == 0) {
            msg[0] = '\0';
            status = s_commands[i].fn(args, msg, sizeof msg);
            break;
        }
    }
    send_ack(seq, status, msg);
}

// Finds records in the byte stream with the rules of FrameReader in
// csi_rig/protocol.py: a candidate that fails (bad version, bad length, bad
// CRC) costs exactly one byte, so a real record that starts inside it is still
// found; a bad CRC is ignored and gets no ACK.
static uint8_t s_buf[2 * PROTO_MAX_RECORD];
static size_t s_fill;

static void drain(void)
{
    size_t pos = 0;
    while (pos < s_fill) {
        if (s_buf[pos] != PROTO_SYNC0) {
            pos++;
            continue;
        }
        if (s_fill - pos < 2) {
            break;      // a lone C5 at the end may be the start of a sync
        }
        if (s_buf[pos + 1] != PROTO_SYNC1) {
            pos++;
            continue;
        }
        if (s_fill - pos < PROTO_HEADER_LEN) {
            break;
        }
        const uint8_t *r = s_buf + pos;
        uint8_t type = r[2];
        uint8_t version = r[3];
        size_t length = (size_t)(r[4] | (r[5] << 8));
        if (version != PROTO_VERSION || length > PROTO_MAX_PAYLOAD) {
            pos++;
            continue;
        }
        size_t total = PROTO_HEADER_LEN + length + PROTO_CRC_LEN;
        if (s_fill - pos < total) {
            break;
        }
        uint32_t want = (uint32_t)r[total - 4] | ((uint32_t)r[total - 3] << 8) | ((uint32_t)r[total - 2] << 16) |
                        ((uint32_t)r[total - 1] << 24);
        if (proto_crc32(r + 2, total - 2 - PROTO_CRC_LEN) != want) {
            pos++;
            continue;
        }
        if (type == T_CMD) {
            run_command(r + PROTO_HEADER_LEN, length);
        }
        pos += total;
    }
    memmove(s_buf, s_buf + pos, s_fill - pos);
    s_fill -= pos;
}

static void cmd_task(void *arg)
{
    (void)arg;
    for (;;) {
        // Room for a whole record is kept free: drain() always leaves less than
        // one record's worth unconsumed, so there is always space for more.
        int n = link_recv(s_buf + s_fill, sizeof s_buf - s_fill, portMAX_DELAY);
        if (n > 0) {
            s_fill += (size_t)n;
            drain();
        }
    }
}

void cmd_init(void)
{
    BaseType_t ok = xTaskCreate(cmd_task, "cmd", 6144, NULL, 5, NULL);
    ESP_ERROR_CHECK(ok == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
}
