/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-02     Hermes Agent DX32-PM1AT transparent UART transport
 */
#include <rtdevice.h>
#include <rthw.h>
#include <board.h>
#include <drv_gpio.h>

#include "dx32_ble.h"

static rt_device_t dx32_uart;
static struct rt_mutex tx_lock;
static rt_bool_t pin_ready;
static volatile rt_uint32_t link_epoch;
/* Owned by tx_lock. A write failure can leave either wire record partial. */
static rt_bool_t tx_fault;
static rt_uint32_t tx_fault_epoch;

/* DX32 pad 4, configured as AT+LED=2, is wired to MCU PB4. */
#define DX32_LINK_PIN GET_PIN(B, 4)

static void link_edge(void *unused)
{
    RT_UNUSED(unused);
    ++link_epoch;
}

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
    result = rt_mutex_init(&tx_lock, "dx32tx", RT_IPC_FLAG_PRIO);
    if (result != RT_EOK)
        return result;
    /* No STREAM: telemetry has an exact LF terminator. No AT commands. */
    result = rt_device_open(uart, RT_DEVICE_OFLAG_RDWR | RT_DEVICE_FLAG_INT_RX);
    if (result != RT_EOK)
    {
        rt_mutex_detach(&tx_lock);
        return result;
    }
    dx32_uart = uart;
    result = rt_pin_attach_irq(DX32_LINK_PIN, PIN_IRQ_MODE_RISING_FALLING, link_edge, RT_NULL);
    if (result == RT_EOK)
    {
        result = rt_pin_irq_enable(DX32_LINK_PIN, PIN_IRQ_ENABLE);
        if (result != RT_EOK)
            rt_pin_detach_irq(DX32_LINK_PIN);
    }
    /* STM32's both-edge enable configures a floating input. Restore the
     * pull-down afterwards; ordinary HAL GPIO init leaves EXTI unchanged. */
    rt_pin_mode(DX32_LINK_PIN, PIN_MODE_INPUT_PULLDOWN);
    pin_ready = result == RT_EOK;
    return result;
}
INIT_DEVICE_EXPORT(dx32_init);

rt_bool_t bluepill_dx32_ready(void)
{
    return dx32_uart != RT_NULL;
}

rt_bool_t bluepill_dx32_link(rt_uint32_t *epoch)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    /* An accidental `pin mode`/`pin write` must not turn the absent radio
     * into a permanently connected signal by driving PB4 or its pull-up. */
    rt_bool_t connected = pin_ready && ((GPIOB->CRL >> 16) & 15U) == 8U &&
                          !(GPIOB->ODR & GPIO_PIN_4) && rt_pin_read(DX32_LINK_PIN) == PIN_HIGH;

    if (epoch != RT_NULL)
        *epoch = link_epoch;
    rt_hw_interrupt_enable(flags);
    return connected;
}

rt_bool_t bluepill_dx32_rx_full(void)
{
    const struct rt_serial_device *serial;
    const struct rt_serial_rx_fifo *fifo;

    if (dx32_uart == RT_NULL)
        return RT_FALSE;
    serial = rt_container_of(dx32_uart, struct rt_serial_device, parent);
    fifo = serial->serial_rx;
    /* The pinned Serial V1 ISR sets is_full at capacity and leaves it set
     * even after overwrites. A read clears it; rx_indicate can miss full. */
    return fifo->is_full;
}

int bluepill_dx32_read_byte(void)
{
    rt_uint8_t byte;
    if (bluepill_dx32_rx_full())
        return -RT_EFULL;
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

static rt_err_t write_uart(const void *bytes, rt_size_t size, rt_uint32_t expected_epoch,
                           rt_bool_t auth_frame)
{
    const rt_uint8_t *p = bytes;
    rt_err_t result;
    rt_bool_t rx_lost = RT_FALSE;

    if (p == RT_NULL || !size || !bluepill_dx32_ready())
        return -RT_EINVAL;
    result = rt_mutex_take(&tx_lock, RT_WAITING_FOREVER);
    if (result != RT_EOK)
        return result;
    for (rt_size_t sent = 0; sent < size; ++sent)
    {
        rt_base_t flags = rt_hw_interrupt_disable();
        rt_uint32_t epoch;
        /* A down/up invalidates queued TX even if the level is high again. */
        if (!bluepill_dx32_link(&epoch) || epoch != expected_epoch || (tx_fault && tx_fault_epoch == epoch))
            result = -RT_EIO;
        else if (auth_frame && bluepill_dx32_rx_full())
        {
            rx_lost = RT_TRUE;
            /* Do not start a record after RX loss. Once the record starts,
             * finish it on this link so the next telemetry record is aligned. */
            if (sent == 0)
                result = -RT_EFULL;
        }
        rt_hw_interrupt_enable(flags);
        if (result != RT_EOK)
            break;

        /* Do not mask RX IRQs while STM32 polls for TX completion. The byte
         * already admitted here can finish; the next byte checks again. */
        if (rt_device_write(dx32_uart, 0, &p[sent], 1) != 1)
        {
            tx_fault = RT_TRUE;
            tx_fault_epoch = expected_epoch;
            result = -RT_EIO;
            break;
        }
    }
    if (result == RT_EOK && rx_lost)
        result = -RT_EFULL;
    rt_mutex_release(&tx_lock);
    return result;
}

rt_err_t bluepill_dx32_write_frame(const void *bytes, rt_size_t size, rt_uint32_t expected_epoch)
{
    return write_uart(bytes, size, expected_epoch, RT_TRUE);
}

rt_err_t bluepill_dx32_write_record(const char *record, rt_size_t size)
{
    rt_uint32_t epoch;

    if (!record || !size || record[size - 1] != '\n')
        return -RT_EINVAL;
    if (!bluepill_dx32_link(&epoch))
        return -RT_ENOSYS;
    return write_uart(record, size, epoch, RT_FALSE);
}
