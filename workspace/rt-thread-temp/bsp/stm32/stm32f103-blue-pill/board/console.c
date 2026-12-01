/*
 * Copyright (c) 2026, Blue Pill CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#include <rtdevice.h>
#include <rthw.h>
#include <st_cdc_console.h>

static rt_device_t console_uart;

void bluepill_console_init(void)
{
    rt_device_t uart = rt_device_find("uart1");

    if (uart != RT_NULL &&
        rt_device_open(uart, RT_DEVICE_OFLAG_RDWR | RT_DEVICE_FLAG_INT_RX |
                            RT_DEVICE_FLAG_STREAM) == RT_EOK)
        console_uart = uart;
}

/* Called with interrupts masked when FinSH acknowledges a handoff. */
void bluepill_st_uart_discard_rx(void)
{
    rt_uint8_t discarded[16];

    if (console_uart != RT_NULL)
    {
        while (rt_device_read(console_uart, 0, discarded, sizeof(discarded)) != 0)
        {
            /* Drain the serial framework's RX FIFO, not the hardware UART. */
        }
    }
}

signed char rt_hw_console_getchar(void)
{
    rt_uint8_t byte;
    rt_base_t key = rt_hw_interrupt_disable();
    int input = bluepill_st_cdc_console_poll();

    /* Do not let a USB ownership change occur between selection and read. */
    if (input == ST_CDC_INPUT_UART && console_uart != RT_NULL &&
        rt_device_read(console_uart, 0, &byte, 1) == 1)
        input = byte;
    rt_hw_interrupt_enable(key);

    if (input < 0)
    {
        rt_thread_mdelay(1);
        return -1;
    }
    return (signed char)input;
}

void rt_hw_console_output(const char *str)
{
    if (!bluepill_st_cdc_console_output(str) && console_uart != RT_NULL)
        rt_device_write(console_uart, 0, str, rt_strlen(str));
}
