/*
 * Copyright (c) 2026, Blue Pill CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent STM32Cube legacy CDC console
 */
#ifndef __BLUEPILL_ST_CDC_CONSOLE_H__
#define __BLUEPILL_ST_CDC_CONSOLE_H__

#include <stdbool.h>

enum
{
    ST_CDC_INPUT_UART = -2,
    ST_CDC_INPUT_NO_DATA = -1,
};

int bluepill_st_cdc_console_poll(void);
/* Long-running shell commands may yield without consuming FinSH's RX reset. */
bool bluepill_st_cdc_handoff_pending(void);
int bluepill_st_cdc_take_rx_reset(void);
int rt_hw_console_take_rx_reset(void);
void bluepill_st_uart_discard_rx(void);
bool bluepill_st_cdc_console_output(const char *str);

#endif
