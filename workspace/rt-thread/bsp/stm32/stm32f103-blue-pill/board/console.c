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
#include "ble_auth/secure_transport.h"
#include "ble_auth/local_console.h"
#endif

static rt_device_t console_uart;

#ifdef BSP_USING_DX32_PM1AT
enum secret_tail
{
    SECRET_TAIL_NONE,
    SECRET_TAIL_OPTIONAL_LF,
    SECRET_TAIL_LINE,
    SECRET_TAIL_PREFIX_LF,
};

/* A handoff changes who owns FinSH, not where late hidden input can arrive. */
static enum secret_tail usb_secret_tail, uart_secret_tail;

static bool secret_line_pending(enum secret_tail tail)
{
    return tail == SECRET_TAIL_LINE || tail == SECRET_TAIL_PREFIX_LF;
}

static int filter_secret_tail(enum secret_tail *tail, int input)
{
    if (input < 0)
        return input;
    if (*tail == SECRET_TAIL_OPTIONAL_LF)
    {
        *tail = SECRET_TAIL_NONE;
        return input == '\n' ? ST_CDC_INPUT_NO_DATA : input;
    }
    if (*tail == SECRET_TAIL_PREFIX_LF)
    {
        *tail = SECRET_TAIL_LINE;
        if (input == '\n')
            return ST_CDC_INPUT_NO_DATA; /* LF belongs to the command or confirmation. */
    }
    if (*tail == SECRET_TAIL_LINE)
    {
        if (input == '\r' || input == '\n')
            *tail = input == '\r' ? SECRET_TAIL_OPTIONAL_LF : SECRET_TAIL_NONE;
        return ST_CDC_INPUT_NO_DATA;
    }
    return input;
}
#endif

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
#ifdef BSP_USING_DX32_PM1AT
    rt_ssize_t count;
#endif

    if (console_uart != RT_NULL)
    {
#ifdef BSP_USING_DX32_PM1AT
        while ((count = rt_device_read(console_uart, 0, discarded, sizeof(discarded))) > 0)
        {
            for (rt_ssize_t i = 0; i < count && uart_secret_tail != SECRET_TAIL_NONE; ++i)
                (void)filter_secret_tail(&uart_secret_tail, discarded[i]);
        }
#else
        while (rt_device_read(console_uart, 0, discarded, sizeof(discarded)) > 0)
        {
            /* Drain the serial framework's RX FIFO, not the hardware UART. */
        }
#endif
    }
}

static int local_uart_byte(void)
{
    rt_uint8_t byte;

    return console_uart != RT_NULL && rt_device_read(console_uart, 0, &byte, 1) == 1
        ? byte : ST_CDC_INPUT_NO_DATA;
}

#ifdef BSP_USING_DX32_PM1AT
#define PROFILE_SYNC_BYTE 0x15 /* Ctrl+U on the trusted local console. */

static rt_thread_t shell_thread;
static uint32_t ble_owner;
static bool uart_override, last_local_usb, secret_command_lf;
static bool profile_sync;
static int console_rx_reset;
static int replay_local = ST_CDC_INPUT_NO_DATA;

static int poll_local_uart(void)
{
    return filter_secret_tail(&uart_secret_tail, local_uart_byte());
}

static int poll_local_usb(void)
{
    return filter_secret_tail(&usb_secret_tail, bluepill_st_cdc_console_poll());
}

static int deliver_local_byte(int input, bool usb)
{
    last_local_usb = usb;
    secret_command_lf = input == '\r';
    /* Clear the local editor without executing a possibly unfinished line.
     * Secret readers and quarantined input do not pass through this hook. */
    if (input == PROFILE_SYNC_BYTE)
    {
        profile_sync = true;
        console_rx_reset = 1;
        return ST_CDC_INPUT_NO_DATA;
    }
    return input;
}

static void close_ble(void)
{
    if (ble_owner)
    {
        bp_secure_revoke(ble_owner);
        console_rx_reset = FINSH_CONSOLE_RESET_HISTORY;
    }
    ble_owner = 0;
}

/* Do not revoke a newer session because the old FinSH owner went away. */
static bool drop_stale_ble_owner(void)
{
    if (!ble_owner || bp_secure_generation() == ble_owner)
        return false;
    ble_owner = 0;
    console_rx_reset = FINSH_CONSOLE_RESET_HISTORY;
    return true;
}

/* Called only by FinSH with interrupts masked. USB wins a tie. */
static bool local_preempts_ble(void)
{
    int usb, uart;

    if (bluepill_st_cdc_handoff_pending())
    {
        close_ble();
        return true;
    }
    if (drop_stale_ble_owner())
        return true;
    usb = poll_local_usb();
    uart = usb < 0 ? poll_local_uart() : ST_CDC_INPUT_NO_DATA;
    if (usb < 0 && uart < 0)
        return false;
    uart_override = usb < 0;
    if (uart_override)
        bluepill_st_uart_discard_rx();
    close_ble();
    /* Other takeover bytes are discarded. A trusted sync request still needs
     * a reply on its port, after preserving the full owner/history reset. */
    profile_sync = (uart_override ? uart : usb) == PROFILE_SYNC_BYTE;
    return true;
}

static int poll_console(void)
{
    int input, uart = ST_CDC_INPUT_NO_DATA;

    if (bluepill_st_cdc_handoff_pending() || console_rx_reset)
        return ST_CDC_INPUT_NO_DATA;
    if (ble_owner)
    {
        if (local_preempts_ble())
            return ST_CDC_INPUT_NO_DATA;
        input = bp_secure_read();
        if (input == 0x03)
            console_rx_reset = 1; /* Ctrl+C also cancels air watch. */
        return input;
    }
    if (replay_local >= 0)
    {
        input = replay_local;
        replay_local = ST_CDC_INPUT_NO_DATA;
        return deliver_local_byte(input, true);
    }
    input = poll_local_usb();
    /* Also drain a quarantined UART while USB owns the shell. Never consume
     * ordinary UART input unless it is eligible to reach the shell. */
    if (secret_line_pending(uart_secret_tail) ||
        (input < 0 && (input == ST_CDC_INPUT_UART || uart_override ||
                       secret_line_pending(usb_secret_tail))))
        uart = poll_local_uart();
    if (input >= 0)
    {
        if (uart_override)
        {
            uart_override = false;
            replay_local = input;
            console_rx_reset = 1;
            return ST_CDC_INPUT_NO_DATA;
        }
        return deliver_local_byte(input, true);
    }
    if (uart >= 0)
    {
        if (secret_line_pending(usb_secret_tail))
            uart_override = true;
        return deliver_local_byte(uart, false);
    }
    ble_owner = bp_secure_generation();
    if (ble_owner)
    {
        /* Reset native editor/history before delivering any authenticated RX. */
        console_rx_reset = FINSH_CONSOLE_RESET_HISTORY;
    }
    return ST_CDC_INPUT_NO_DATA;
}

rt_bool_t rt_hw_console_admit_command(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    /* This is the admission point, not a lock held across MSH execution.
     * A later invalidation cancels only subsequent commands. */
    rt_bool_t admit = !drop_stale_ble_owner() && !console_rx_reset &&
                      !bluepill_st_cdc_handoff_pending();
    rt_hw_interrupt_enable(key);
    return admit;
}

int rt_hw_console_take_rx_reset(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    int reset;
    bool sync;

    if (bluepill_st_cdc_take_rx_reset())
    {
        profile_sync = false;
        close_ble();
        uart_override = false;
        replay_local = ST_CDC_INPUT_NO_DATA;
        if (console_rx_reset == 0)
            console_rx_reset = 1;
    }
    reset = console_rx_reset;
    sync = profile_sync && reset != 0;
    profile_sync = false;
    console_rx_reset = 0;
    rt_hw_interrupt_enable(key);
    if (sync)
        rt_kprintf("\n@PROFILE1 READY\n");
    return reset;
}

rt_bool_t bluepill_dx32_poll_handoff(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    rt_bool_t pending = console_rx_reset || bluepill_st_cdc_handoff_pending() ||
                       (ble_owner && local_preempts_ble());
    rt_hw_interrupt_enable(key);
    return pending;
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
    rt_kprintf("console: fixed USB/UART and authenticated BLE routes\n");
    return -RT_EPERM;
}
MSH_CMD_EXPORT_ALIAS(fixed_console, console, show fixed console policy);

/* The MSH handler reads secrets from the originating local transport, not
 * through FinSH's editor, echo, history or command-line storage. */
bool bp_console_is_local(void)
{
    return in_shell_thread() && !ble_owner && !console_rx_reset &&
           !bluepill_st_cdc_handoff_pending();
}

uint32_t bp_console_ble_owner(void)
{
    return in_shell_thread() ? ble_owner : 0;
}

int bp_console_secret_byte(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    int byte = -1;
    if (bp_console_is_local())
    {
        if (last_local_usb)
        {
            byte = bluepill_st_cdc_console_poll();
            if (byte == ST_CDC_INPUT_UART)
                byte = -2; /* Origin went away. Never fall back for a secret. */
        }
        else
            byte = local_uart_byte();
        if (byte >= 0 && byte != 3 && secret_command_lf)
        {
            secret_command_lf = false;
            if (byte == '\n')
                byte = ST_CDC_INPUT_NO_DATA;
        }
    }
    else
        byte = -2;
    rt_hw_interrupt_enable(flags);
    return byte;
}

void bp_console_secret_end(int delimiter, bool confirmation_lf_pending)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    enum secret_tail *tail = last_local_usb ? &usb_secret_tail : &uart_secret_tail;

    if (delimiter < 0)
        *tail = (secret_command_lf || confirmation_lf_pending) ? SECRET_TAIL_PREFIX_LF : SECRET_TAIL_LINE;
    else
    {
        *tail = delimiter == '\r' ? SECRET_TAIL_OPTIONAL_LF : SECRET_TAIL_NONE;
        if (!last_local_usb)
            bluepill_st_uart_discard_rx();
        else
        {
            int byte;
            while ((byte = bluepill_st_cdc_console_poll()) >= 0)
                (void)filter_secret_tail(tail, byte);
        }
    }
    rt_hw_interrupt_enable(flags);
}
#endif

signed char rt_hw_console_getchar(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
#ifdef BSP_USING_DX32_PM1AT
    if (shell_thread == RT_NULL)
        shell_thread = rt_thread_self();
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
    /* Background/kernel diagnostics stay local, not in the BLE session. */
    if (in_shell_thread())
    {
        if (ble_owner)
        {
            bp_secure_write_shell(ble_owner, str);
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
