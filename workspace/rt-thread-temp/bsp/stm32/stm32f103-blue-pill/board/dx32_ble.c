/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-02     Hermes Agent DX32-PM1AT transparent UART transport
 */
#include <rtdevice.h>

#include "dx32_ble.h"

static rt_device_t dx32_uart;
static rt_bool_t at_line_start = RT_TRUE;

static int dx32_init(void)
{
    struct serial_configure config = RT_SERIAL_CONFIG_DEFAULT;
    rt_device_t uart = rt_device_find("uart3");
    rt_err_t result;

    if (uart == RT_NULL || uart->type != RT_Device_Class_Char)
        return -RT_ENOENT;
    if (uart->ref_count != 0)
        return -RT_EBUSY;
    result = rt_device_control(uart, RT_DEVICE_CTRL_CONFIG, &config);
    if (result != RT_EOK)
        return result;
    /* No STREAM: telemetry has an exact LF terminator. No AT commands. */
    result = rt_device_open(uart, RT_DEVICE_OFLAG_RDWR | RT_DEVICE_FLAG_INT_RX);
    if (result == RT_EOK)
        dx32_uart = uart;
    return result;
}
INIT_DEVICE_EXPORT(dx32_init);

rt_bool_t bluepill_dx32_ready(void)
{
    return dx32_uart != RT_NULL;
}

int bluepill_dx32_read_byte(void)
{
    rt_uint8_t byte;
    return dx32_uart != RT_NULL && rt_device_read(dx32_uart, 0, &byte, 1) == 1 ? byte : -1;
}

void bluepill_dx32_discard_rx(void)
{
    rt_uint8_t discarded[16];

    /* The caller masks interrupts: the interrupt RX FIFO cannot refill. */
    if (dx32_uart != RT_NULL)
        while (rt_device_read(dx32_uart, 0, discarded, sizeof(discarded)) > 0)
        {
        }
}

static rt_err_t write_raw(const char *bytes, rt_size_t size)
{
    rt_ssize_t written;

    if (dx32_uart == RT_NULL)
        return -RT_ENOSYS;
    written = rt_device_write(dx32_uart, 0, bytes, size);
    /* A failed TC poll can mean a byte left the MCU even if not counted. */
    at_line_start = written == (rt_ssize_t)size && bytes[size - 1] == '\n';
    return written == (rt_ssize_t)size ? RT_EOK : -RT_EIO;
}

void bluepill_dx32_console_write(const char *text)
{
    while (*text)
    {
        const char *end = text;
        while (*end && *end != '\n')
            ++end;
        if (end != text && write_raw(text, end - text) != RT_EOK)
            return;
        if (*end == '\0' || write_raw("\r\n", 2) != RT_EOK)
            return;
        text = end + 1;
    }
}

rt_err_t bluepill_dx32_write_record(const char *record, rt_size_t size)
{
    /* Keep the record at a line boundary even after a short write or when
     * FinSH echo is off and its last output was a partial prompt. */
    if (!at_line_start && write_raw("\n", 1) != RT_EOK)
        return -RT_EIO;
    return write_raw(record, size);
}
