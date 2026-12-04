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
/* Transparent link; intentionally reports down while management owns UART3. */
rt_bool_t bluepill_dx32_link(rt_uint32_t *epoch);
/* One IRQ-safe consumer, notified on link edges and RX burst/error hints. */
void bluepill_dx32_set_wakeup(void (*notify)(void));
/* Caller masks interrupts for UART3 RX operations. Full or a hardware RX
 * error means possible loss; read_byte returns -RT_EFULL without consuming,
 * or -1 if empty. During management, read_byte returns -1 and discard_rx
 * leaves the management response untouched. */
rt_bool_t bluepill_dx32_rx_full(void);
int bluepill_dx32_read_byte(void);
void bluepill_dx32_discard_rx(void);
/* Optional can_start must be a side-effect-free, IRQ-safe predicate: it
 * runs with IRQs masked and tx_lock held to admit the first DR write.
 * -RT_EPERM: not admitted, nothing sent.
 * -RT_EFULL: possible RX loss; sent either no bytes or the whole frame.
 * -RT_EIO: link ended or TX failed; the frame may be partial. */
rt_err_t bluepill_dx32_write_frame(const void *bytes, rt_size_t size, rt_uint32_t expected_epoch,
                                 rt_bool_t (*can_start)(rt_uint32_t), rt_uint32_t owner);
rt_err_t bluepill_dx32_write_record(const char *record, rt_size_t size);
/* Thread context: block ordinary TX, finish in-flight TX, send the module's
 * sole transparent-mode AT command and wait for PB4 to confirm disconnect.
 * Never start the command on a newer live epoch. */
rt_err_t bluepill_dx32_disconnect(rt_uint32_t expected_epoch);
rt_bool_t bluepill_dx32_disconnect_pending(void);

/* Thread context, disconnected only. Returns the manufacturer's AD value
 * as hex in wire byte order, without the AD length/type. Empty is allowed. */
#define BLUEPILL_DX32_MANUFACTURER_HEX_SIZE 37u
rt_err_t bluepill_dx32_read_manufacturer(char hex[BLUEPILL_DX32_MANUFACTURER_HEX_SIZE]);

/* Serial V1 USART3 hook, after its normal interrupt RX handling. */
void bluepill_dx32_after_rx_isr(rt_uint32_t entry_sr);

/* Long-running FinSH commands must yield to the console handoff. */
rt_bool_t bluepill_dx32_poll_handoff(void);

#endif
