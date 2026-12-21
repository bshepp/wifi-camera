// Commands from the host: read the link, find records, run the command, send
// its ACK.
#pragma once

#include <stddef.h>

// Runs a command. args is the rest of the line after the name (leading spaces
// removed, possibly empty). Writes a short ASCII message to msg and returns
// the ACK status (ACK_OK, ACK_UNKNOWN, ACK_BAD_VALUE or ACK_BUSY in proto.h).
// The ACK goes out after the function returns, so records the function queues
// come before it.
typedef int (*cmd_fn_t)(const char *args, char *msg, size_t msg_cap);

void cmd_register(const char *name, cmd_fn_t fn);   // before cmd_init; the name must outlive the program
void cmd_init(void);                                // starts the task that reads the link and dispatches
