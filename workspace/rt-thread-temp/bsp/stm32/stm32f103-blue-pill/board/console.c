/*
 * Copyright (c) 2026, Blue Pill CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 */
#include <rtdevice.h>
#include <rthw.h>
#include <st_cdc_console.h>
#ifdef BSP_USING_DX32_PM1AT
#include <stdarg.h>
#include <board.h>
#include <finsh.h>
#include "dx32_ble.h"
#endif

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
        while (rt_device_read(console_uart, 0, discarded, sizeof(discarded)) > 0)
        {
            /* Drain the serial framework's RX FIFO, not the hardware UART. */
        }
    }
}

static int local_uart_byte(void)
{
    rt_uint8_t byte;

    return console_uart != RT_NULL && rt_device_read(console_uart, 0, &byte, 1) == 1
        ? byte : ST_CDC_INPUT_NO_DATA;
}

#ifdef BSP_USING_DX32_PM1AT
/* A local operator arms a fixed window, not a remote connection or login. */
#define BLE_MSH_WINDOW_SECONDS 60
#define BLE_MSH_CLAIM 0x1d /* Ctrl+] */
#define BLE_CTRL_C    0x03

enum ble_msh_state { BLE_CLOSED, BLE_ARMED, BLE_OWNED };
static enum ble_msh_state ble_state;
static rt_tick_t armed_at;
static rt_thread_t shell_thread;
static rt_bool_t uart_override;
static int console_rx_reset;
static int replay_usb = ST_CDC_INPUT_NO_DATA;

/* Clock wrap is safe: the window is much shorter than the tick period. */
static rt_bool_t ble_expired(void)
{
    return (rt_tick_t)(rt_tick_get() - armed_at) >= BLE_MSH_WINDOW_SECONDS * RT_TICK_PER_SECOND;
}

static void close_ble(void)
{
    if (ble_state == BLE_OWNED)
        console_rx_reset = FINSH_CONSOLE_RESET_HISTORY;
    ble_state = BLE_CLOSED;
}

/* Only FinSH calls this with PRIMASK set. USB wins a tie. */
static rt_bool_t local_preempts_ble(void)
{
    int usb, uart;

    if (bluepill_st_cdc_handoff_pending())
        return RT_TRUE;
    usb = bluepill_st_cdc_console_poll();
    uart = usb < 0 ? local_uart_byte() : ST_CDC_INPUT_NO_DATA;
    if (usb < 0 && uart < 0 && !ble_expired())
        return RT_FALSE;
    if (usb >= 0)
        uart_override = RT_FALSE;
    else if (uart >= 0)
    {
        uart_override = RT_TRUE;
        bluepill_st_uart_discard_rx();
    }
    close_ble();
    return RT_TRUE;
}

/* FinSH is the sole reader. The USB IRQ can change local configuration
 * independently; poll it and both serial FIFOs with interrupts masked. */
static int poll_console(void)
{
    int usb;

    if (bluepill_st_cdc_handoff_pending() || console_rx_reset != 0)
        return ST_CDC_INPUT_NO_DATA;

    if (ble_state == BLE_OWNED)
    {
        /* Physical input wins, even if CDC is configured but idle. Consume
         * the recovery key and present a clean local prompt. */
        if (local_preempts_ble())
            return ST_CDC_INPUT_NO_DATA;
        usb = bluepill_dx32_read_byte();
        if (usb == BLE_CTRL_C)
            console_rx_reset = 1; /* Also deliver Ctrl+C to an active air watch. */
        if (usb == BLE_MSH_CLAIM)
        {
            console_rx_reset = FINSH_CONSOLE_RESET_HISTORY; /* Resync the editor. */
            return ST_CDC_INPUT_NO_DATA;
        }
        return usb;
    }
    if (replay_usb >= 0)
    {
        usb = replay_usb;
        replay_usb = ST_CDC_INPUT_NO_DATA;
        return usb;
    }
    usb = bluepill_st_cdc_console_poll();
    if (uart_override && usb >= 0)
    {
        close_ble();
        uart_override = RT_FALSE;
        replay_usb = usb;
        console_rx_reset = 1;
        return ST_CDC_INPUT_NO_DATA;
    }
    if (usb == ST_CDC_INPUT_UART || uart_override)
        usb = local_uart_byte();

    if (ble_state == BLE_ARMED)
    {
        /* An idle USB connection must not hide UART1's cancellation. */
        if (usb == ST_CDC_INPUT_NO_DATA && !uart_override && local_uart_byte() == BLE_CTRL_C)
        {
            uart_override = RT_TRUE;
            bluepill_st_uart_discard_rx();
            usb = BLE_CTRL_C;
        }
        if (ble_expired() || usb == BLE_CTRL_C)
        {
            close_ble();
            if (usb == BLE_CTRL_C)
                console_rx_reset = 1;
        }
        else if (usb < 0)
        {
            /* Discard status notices and arbitrary input before the explicit
             * claim. Bound the masked time even under UART flood. */
            for (int i = 0; i < 16; ++i)
            {
                int byte = bluepill_dx32_read_byte();
                if (byte < 0)
                    break;
                if (byte == BLE_MSH_CLAIM)
                {
                    ble_state = BLE_OWNED;
                    console_rx_reset = FINSH_CONSOLE_RESET_HISTORY;
                    break;
                }
            }
        }
    }
    return usb;
}

int rt_hw_console_take_rx_reset(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    int reset;

    if (bluepill_st_cdc_take_rx_reset())
    {
        close_ble();
        uart_override = RT_FALSE;
        replay_usb = ST_CDC_INPUT_NO_DATA;
        if (console_rx_reset == 0)
            console_rx_reset = 1;
    }
    reset = console_rx_reset;
    console_rx_reset = 0;
    rt_hw_interrupt_enable(key);
    return reset;
}

/* Poll local input/expiry and revoke BLE ownership if either requests it. */
rt_bool_t bluepill_dx32_poll_handoff(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    rt_bool_t pending = console_rx_reset != 0 || bluepill_st_cdc_handoff_pending() ||
                       (ble_state == BLE_OWNED && local_preempts_ble());
    rt_hw_interrupt_enable(key);
    return pending;
}

rt_bool_t bluepill_dx32_msh_can_publish(void)
{
    /* Local air send is telemetry-only and does not need an MSH lease. */
    return ble_state != BLE_OWNED || !bluepill_dx32_poll_handoff();
}

/* Hardware exception state also covers faults outside RT-Thread's IRQ accounting. */
static rt_bool_t in_shell_thread(void)
{
    return shell_thread != RT_NULL && __get_IPSR() == 0 && rt_thread_self() == shell_thread;
}

/* Override the weak kernel formatter here, where console routes are owned.
 * Unrelated diagnostics must not overwrite the FinSH output during UART TX. */
int rt_kprintf(const char *fmt, ...)
{
    static char shell_buf[RT_CONSOLEBUF_SIZE];
    static char local_buf[RT_CONSOLEBUF_SIZE];
    char *buf = in_shell_thread() ? shell_buf : local_buf;
    va_list args;
    int length;

    if (!rt_console_output_get_enabled())
        return 0;
    va_start(args, fmt);
    length = rt_vsnprintf(buf, RT_CONSOLEBUF_SIZE - 1, fmt, args);
    va_end(args);
    rt_hw_console_output(buf);
    return length < RT_CONSOLEBUF_SIZE ? length : RT_CONSOLEBUF_SIZE - 1;
}

static int fixed_console(int argc, char **argv)
{
    RT_UNUSED(argc);
    RT_UNUSED(argv);
    rt_kprintf("console: fixed routes; use the local console to arm BLE MSH\n");
    return -RT_EPERM;
}
MSH_CMD_EXPORT_ALIAS(fixed_console, console, show fixed console policy);

static int ble(int argc, char **argv)
{
    if (argc == 3 && rt_strcmp(argv[1], "msh") == 0)
    {
        if (rt_strcmp(argv[2], "off") == 0)
        {
            rt_kprintf("ble: MSH closed\n");
            close_ble();
            return RT_EOK;
        }
        if (rt_strcmp(argv[2], "on") == 0)
        {
            rt_base_t key;
            if (ble_state == BLE_OWNED)
            {
                rt_kprintf("ble: arm from the local console only\n");
                return -RT_EPERM;
            }
            if (!bluepill_dx32_ready())
            {
                rt_kprintf("ble: uart3 unavailable\n");
                return -RT_ENOSYS;
            }
            key = rt_hw_interrupt_disable();
            bluepill_dx32_discard_rx();
            shell_thread = rt_thread_self();
            armed_at = rt_tick_get();
            ble_state = BLE_ARMED;
            rt_hw_interrupt_enable(key);
            rt_kprintf("ble: MSH armed for %u s; send Ctrl+] to claim; local Ctrl+C takes back\n",
                       BLE_MSH_WINDOW_SECONDS);
            return RT_EOK;
        }
    }
    rt_kprintf("Usage: ble msh on|off\n");
    return -RT_EINVAL;
}
MSH_CMD_EXPORT(ble, Arm or close the trusted bench BLE MSH window);
#endif

signed char rt_hw_console_getchar(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
#ifdef BSP_USING_DX32_PM1AT
    int input = poll_console();
#else
    int input = bluepill_st_cdc_console_poll();

    /* Do not let a USB ownership change occur between selection and read. */
    if (input == ST_CDC_INPUT_UART)
        input = local_uart_byte();
#endif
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
#ifdef BSP_USING_DX32_PM1AT
    /* Background/kernel diagnostics stay local, not on the bench shell. */
    if (in_shell_thread())
    {
        if (ble_state == BLE_OWNED)
        {
            if (!ble_expired() && !bluepill_st_cdc_handoff_pending())
                bluepill_dx32_console_write(str);
            return;
        }
        if (console_rx_reset == FINSH_CONSOLE_RESET_HISTORY)
            return; /* FinSH will emit a fresh local prompt after acknowledging. */
    }
    if (!uart_override && bluepill_st_cdc_console_output(str))
        return;
    if (console_uart != RT_NULL)
#else
    if (!bluepill_st_cdc_console_output(str) && console_uart != RT_NULL)
#endif
        rt_device_write(console_uart, 0, str, rt_strlen(str));
}
