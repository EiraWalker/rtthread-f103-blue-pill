/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-03     Hermes Agent Local BLE provisioning console interface
 */
#ifndef BP_LOCAL_CONSOLE_H
#define BP_LOCAL_CONSOLE_H
#include <stdbool.h>
#include <stdint.h>

bool bp_console_is_local(void);
uint32_t bp_console_ble_owner(void);
/* Read only the originating transport: -1 means no data, -2 means lost. */
int bp_console_secret_byte(void);
/* Pass the consumed CR/LF, or -1 to discard input through the next line. */
void bp_console_secret_end(int delimiter);
#endif
