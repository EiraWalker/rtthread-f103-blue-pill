/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-02     Hermes Agent DX32-PM1AT transparent UART transport
 */
#ifndef __BLUEPILL_DX32_BLE_H__
#define __BLUEPILL_DX32_BLE_H__

#include <rtthread.h>

/* The console and air command share this raw 115200 8N1 UART. All TX is
 * from FinSH, so one telemetry record and editor output cannot interleave. */
rt_bool_t bluepill_dx32_ready(void);
int bluepill_dx32_read_byte(void);
void bluepill_dx32_discard_rx(void);
void bluepill_dx32_console_write(const char *text);
rt_err_t bluepill_dx32_write_record(const char *record, rt_size_t size);

/* Long-running FinSH commands must yield to the console handoff. */
rt_bool_t bluepill_dx32_poll_handoff(void);
rt_bool_t bluepill_dx32_msh_can_publish(void);

#endif
