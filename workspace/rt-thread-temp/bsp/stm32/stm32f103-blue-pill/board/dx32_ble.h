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
rt_bool_t bluepill_dx32_link(rt_uint32_t *epoch);
/* Caller masks interrupts for these UART3 RX operations. Full means possible
 * loss; read_byte returns -RT_EFULL without consuming, or -1 if empty. */
rt_bool_t bluepill_dx32_rx_full(void);
int bluepill_dx32_read_byte(void);
void bluepill_dx32_discard_rx(void);
/* -RT_EFULL: possible RX loss; sent either no bytes or the whole frame.
 * -RT_EIO: link ended or TX failed; the frame may be partial. */
rt_err_t bluepill_dx32_write_frame(const void *bytes, rt_size_t size, rt_uint32_t expected_epoch);
rt_err_t bluepill_dx32_write_record(const char *record, rt_size_t size);

/* Long-running FinSH commands must yield to the console handoff. */
rt_bool_t bluepill_dx32_poll_handoff(void);

#endif
