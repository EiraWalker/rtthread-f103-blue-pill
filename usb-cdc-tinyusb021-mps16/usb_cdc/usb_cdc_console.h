/*
 * Copyright (c) 2026, Blue Pill USB CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent Blue Pill Nano USB CDC integration
 */
#ifndef __BLUEPILL_USB_CDC_CONSOLE_H__
#define __BLUEPILL_USB_CDC_CONSOLE_H__

#include <stdbool.h>

/* True if USB owns the console or the shell must consume a handoff first. */
bool bluepill_usb_cdc_getchar(int *ch);
bool bluepill_usb_cdc_output(const char *str);
bool bluepill_usb_cdc_takeover(void);

/* Called by the USB worker with interrupts disabled on an ownership edge. */
void bluepill_uart_console_discard_rx(void);

#endif
