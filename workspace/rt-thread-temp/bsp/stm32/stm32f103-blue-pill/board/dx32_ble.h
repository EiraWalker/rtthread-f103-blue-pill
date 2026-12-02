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

/* UART3 TX calls are serialized in thread context; one complete telemetry
 * record is written without intervening console bytes. */
rt_bool_t bluepill_dx32_ready(void);
int bluepill_dx32_read_byte(void);
void bluepill_dx32_discard_rx(void);
/* Check shell ownership after acquiring the shared TX lock. */
void bluepill_dx32_console_write(const char *text, rt_bool_t (*allowed)(void));
rt_err_t bluepill_dx32_write_record(const char *record, rt_size_t size);

/* Long-running FinSH commands must yield to the console handoff. */
rt_bool_t bluepill_dx32_poll_handoff(void);

#endif
