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
static void (*transport_wakeup)(void);
static rt_uint8_t rx_fault;
static rt_bool_t disconnecting, disconnect_saw_down;
/* The owner holds tx_lock for a whole record. IRQ-masked access to the
 * published job keeps the ISR from retaining a pointer into its stack. */
struct dx32_tx_job
{
    const rt_uint8_t *next;
    rt_size_t remaining;
    rt_uint32_t epoch, owner;
    rt_tick_t start;
    rt_bool_t (*can_start)(rt_uint32_t);
    rt_err_t result;
    rt_uint8_t auth_frame, control, started, rx_lost;
};
static struct dx32_tx_job *tx_job;
static struct rt_completion tx_done;
/* A write failure can leave either wire record partial. */
static rt_bool_t tx_fault;
static rt_uint32_t tx_fault_epoch;

/* Module pad 4 is an AT+LED=2 output; MCU PB4 must never drive it. */
#define DX32_LINK_PIN GET_PIN(B, 4)
#ifdef BSP_DX32_LINK_ACTIVE_LOW
#define DX32_LINK_PULL GPIO_PULLUP
#define DX32_LINK_ACTIVE PIN_LOW
#define DX32_LINK_ODR GPIO_PIN_4
#else
#define DX32_LINK_PULL GPIO_PULLDOWN
#define DX32_LINK_ACTIVE PIN_HIGH
#define DX32_LINK_ODR 0u
#endif
#define DX32_RX_WAKE_WATERMARK 16u
#define DX32_TX_IRQS (USART_CR1_TXEIE | USART_CR1_TCIE)
#define DX32_RX_ERRORS (USART_SR_ORE | USART_SR_NE | USART_SR_FE | USART_SR_PE)
/* 115200 8N1 puts the longest caller's record (<128 bytes) under 12 ms.
 * Allow IRQ latency and tick rounding, but never poll or wait indefinitely. */
#define DX32_TX_WAIT_TICKS ((40 * RT_TICK_PER_SECOND + 999) / 1000)
#define DX32_DISCONNECT_LOCK_TICKS ((80 * RT_TICK_PER_SECOND + 999) / 1000)
#define DX32_DISCONNECT_WAIT_TICKS ((250 * RT_TICK_PER_SECOND + 999) / 1000)

static rt_bool_t link_pin_valid(void)
{
    return pin_ready && ((GPIOB->CRL >> 16) & 15U) == 8U &&
           (GPIOB->ODR & GPIO_PIN_4) == DX32_LINK_ODR;
}

static void configure_link_input(void)
{
    /* This BSP owns the status input; generic GPIO mutations are blocked. */
    GPIO_InitTypeDef config = {.Pin = GPIO_PIN_4, .Mode = GPIO_MODE_INPUT, .Pull = DX32_LINK_PULL};

    HAL_GPIO_Init(GPIOB, &config);
}

static void link_edge(void *unused)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    RT_UNUSED(unused);
    ++link_epoch;
    if (disconnecting && link_pin_valid() && rt_pin_read(DX32_LINK_PIN) != DX32_LINK_ACTIVE)
        disconnect_saw_down = RT_TRUE;
    rt_hw_interrupt_enable(flags);
    if (transport_wakeup)
        transport_wakeup();
}

static rt_err_t rx_indicate(rt_device_t dev, rt_size_t size)
{
    RT_UNUSED(dev);
    /* V1 reports the FIFO level, not the number of new bytes. The timed
     * fallback handles short inputs and capacity loss without an IRQ hint. */
    if (size == DX32_RX_WAKE_WATERMARK && transport_wakeup)
        transport_wakeup();
    return RT_EOK;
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
    /* No STREAM: telemetry and the disconnect command have exact endings. */
    result = rt_device_open(uart, RT_DEVICE_OFLAG_RDWR | RT_DEVICE_FLAG_INT_RX);
    if (result != RT_EOK)
    {
        rt_mutex_detach(&tx_lock);
        return result;
    }
    dx32_uart = uart;
    configure_link_input();
    result = rt_pin_attach_irq(DX32_LINK_PIN, PIN_IRQ_MODE_RISING_FALLING, link_edge, RT_NULL);
    if (result == RT_EOK)
    {
        result = rt_pin_irq_enable(DX32_LINK_PIN, PIN_IRQ_ENABLE);
        if (result != RT_EOK)
            rt_pin_detach_irq(DX32_LINK_PIN);
    }
    /* STM32's both-edge enable configures a floating input. Restore the
     * disconnected-state bias; ordinary HAL GPIO init leaves EXTI unchanged. */
    configure_link_input();
    pin_ready = result == RT_EOK;
    return result;
}
INIT_DEVICE_EXPORT(dx32_init);

rt_bool_t bluepill_dx32_ready(void)
{
    return dx32_uart != RT_NULL;
}

void bluepill_dx32_set_wakeup(void (*notify)(void))
{
    rt_base_t flags = rt_hw_interrupt_disable();

    transport_wakeup = notify;
    if (dx32_uart != RT_NULL)
        (void)rt_device_set_rx_indicate(dx32_uart, rx_indicate);
    rt_hw_interrupt_enable(flags);
}

static rt_bool_t link_is_connected(void)
{
    /* Reject an accidental `pin mode`/`pin write` changing direction or bias. */
    return link_pin_valid() && rt_pin_read(DX32_LINK_PIN) == DX32_LINK_ACTIVE;
}

rt_bool_t bluepill_dx32_disconnect_pending(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    rt_bool_t pending = disconnecting;
    rt_hw_interrupt_enable(flags);
    return pending;
}

rt_bool_t bluepill_dx32_link(rt_uint32_t *epoch)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    rt_bool_t connected = link_is_connected();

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
    return rx_fault || fifo->is_full;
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
    rx_fault = RT_FALSE;
}

static rt_bool_t link_edge_unhandled(void)
{
    /* USART3 can preempt EXTI4, including between HAL clearing PR and
     * link_edge advancing the epoch. A coalesced down/up also leaves PR set. */
    return NVIC_GetActive(EXTI4_IRQn) || (EXTI->PR & GPIO_PIN_4);
}

static rt_bool_t tx_epoch_live(rt_uint32_t epoch)
{
    return link_epoch == epoch && link_is_connected() && !link_edge_unhandled();
}

/* Caller masks IRQs. A TX failure or truncation forbids appending data. */
static void tx_retire(struct dx32_tx_job *job, rt_err_t result, rt_bool_t fault)
{
    USART3->CR1 &= ~DX32_TX_IRQS;
    tx_job = RT_NULL;
    job->result = result;
    if (fault && (!job->control || job->started))
    {
        tx_fault = RT_TRUE;
        tx_fault_epoch = job->epoch;
    }
}

void bluepill_dx32_after_rx_isr(rt_uint32_t entry_sr)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    struct dx32_tx_job *job = tx_job;
    rt_uint32_t sr = USART3->SR;
    rt_err_t result = -RT_EIO;
    rt_bool_t fault = RT_FALSE;
    rt_bool_t complete;

    if ((sr | entry_sr) & DX32_RX_ERRORS)
    {
        /* RX errors mean lost input, not a TX fault. The stock RX path
         * reads DR for RXNE. If only an error remains, finish the F1
         * SR/DR clear sequence so ORE can't keep the IRQ asserted. */
        if ((sr & DX32_RX_ERRORS) && !(sr & USART_SR_RXNE))
            (void)USART3->DR;
        if (!rx_fault)
        {
            rx_fault = RT_TRUE;
            if (transport_wakeup)
                transport_wakeup();
        }
    }
    if (job == RT_NULL)
        goto out;
    if (!tx_epoch_live(job->epoch))
    {
        fault = job->started;
        goto finish;
    }
    complete = !job->remaining && (sr & USART_SR_TC);
    if ((USART3->CR1 & (USART_CR1_UE | USART_CR1_TE)) != (USART_CR1_UE | USART_CR1_TE) ||
        (!complete && rt_tick_get() - job->start >= DX32_TX_WAIT_TICKS))
    {
        fault = RT_TRUE;
        goto finish;
    }
    /* If RX arrived after the stock RX pass, let it run again first. */
    if (sr & USART_SR_RXNE)
        goto out;
    if (job->auth_frame && bluepill_dx32_rx_full())
    {
        job->rx_lost = RT_TRUE;
        if (!job->started)
        {
            result = -RT_EFULL;
            goto finish;
        }
    }
    if (complete)
    {
        result = job->rx_lost ? -RT_EFULL : RT_EOK;
        goto finish;
    }
    if (!job->remaining || !(sr & USART_SR_TXE))
        goto out;
    if (!job->started && disconnecting && !job->control)
    {
        result = -RT_EBUSY;
        goto finish;
    }
    if (!job->started && job->can_start && !job->can_start(job->owner))
    {
        result = -RT_EPERM;
        goto finish;
    }
    /* Leave an RX byte arriving during admission to the stock handler.
     * The F1 SR read followed by the DR write also clears TC. No IRQ
     * can change owner/epoch between validation and this DR write. */
    if (USART3->SR & (USART_SR_RXNE | DX32_RX_ERRORS))
        goto out;
    if (link_edge_unhandled())
    {
        fault = job->started;
        goto finish;
    }
    USART3->DR = *job->next++;
    job->started = RT_TRUE;
    if (!--job->remaining)
        USART3->CR1 = (USART3->CR1 & ~USART_CR1_TXEIE) | USART_CR1_TCIE;
    goto out;

finish:
    tx_retire(job, result, fault);
    rt_completion_done(&tx_done);
out:
    rt_hw_interrupt_enable(flags);
}

/* Caller holds tx_lock. Completion is bounded even if TXE/TC never arrives. */
static rt_err_t send_locked(const void *bytes, rt_size_t size, rt_uint32_t expected_epoch,
                            rt_bool_t auth_frame, rt_bool_t (*can_start)(rt_uint32_t),
                            rt_uint32_t owner, rt_bool_t control)
{
    struct dx32_tx_job job =
    {
        .next = bytes, .remaining = size, .epoch = expected_epoch, .owner = owner,
        .can_start = can_start, .auth_frame = auth_frame, .control = control,
    };
    rt_base_t flags = rt_hw_interrupt_disable();

    if (disconnecting != control)
        job.result = -RT_EBUSY;
    else if (!tx_epoch_live(expected_epoch) ||
             (!control && tx_fault && tx_fault_epoch == expected_epoch) ||
             (control && ((USART3->CR1 & (USART_CR1_UE | USART_CR1_TE | DX32_TX_IRQS)) !=
                          (USART_CR1_UE | USART_CR1_TE) || !(USART3->SR & USART_SR_TC))))
        job.result = -RT_EIO;
    else
    {
        rt_tick_t elapsed;
        rt_completion_init(&tx_done);
        job.start = rt_tick_get();
        tx_job = &job;
        USART3->CR1 |= USART_CR1_TXEIE;
        rt_hw_interrupt_enable(flags);

        elapsed = rt_tick_get() - job.start;
        if (elapsed < DX32_TX_WAIT_TICKS)
            (void)rt_completion_wait(&tx_done, DX32_TX_WAIT_TICKS - elapsed);

        flags = rt_hw_interrupt_disable();
        if (tx_job == &job)
            tx_retire(&job, -RT_EIO, RT_TRUE);
    }
    rt_hw_interrupt_enable(flags);
    return job.result;
}

static rt_err_t write_uart(const void *bytes, rt_size_t size, rt_uint32_t epoch,
                           rt_bool_t auth_frame, rt_bool_t (*can_start)(rt_uint32_t), rt_uint32_t owner)
{
    rt_err_t result;

    if (!bytes || !size || !bluepill_dx32_ready())
        return -RT_EINVAL;
    if (bluepill_dx32_disconnect_pending())
        return -RT_EBUSY;
    result = rt_mutex_take(&tx_lock, RT_WAITING_FOREVER);
    if (result == RT_EOK)
    {
        result = send_locked(bytes, size, epoch, auth_frame, can_start, owner, RT_FALSE);
        rt_mutex_release(&tx_lock);
    }
    return result;
}

rt_err_t bluepill_dx32_disconnect(rt_uint32_t expected_epoch)
{
    static const char command[] = "AT+DSCET=1\r\n";
    rt_base_t flags = rt_hw_interrupt_disable();
    rt_err_t result = RT_EOK;
    rt_bool_t locked = RT_FALSE;

    if (!bluepill_dx32_ready() || !link_pin_valid())
        result = -RT_EIO;
    else if (disconnecting)
        result = -RT_EBUSY;
    else if (!link_is_connected())
    {
        rt_hw_interrupt_enable(flags);
        return RT_EOK; /* Already down; don't send AT in command mode. */
    }
    else if (!tx_epoch_live(expected_epoch))
        result = -RT_EPERM;
    if (result != RT_EOK)
    {
        rt_hw_interrupt_enable(flags);
        return result;
    }
    disconnect_saw_down = RT_FALSE;
    disconnecting = RT_TRUE; /* Stop new records before waiting for the current one. */
    rt_hw_interrupt_enable(flags);

    result = rt_mutex_take(&tx_lock, DX32_DISCONNECT_LOCK_TICKS);
    if (result == RT_EOK)
    {
        rt_tick_t start;

        locked = RT_TRUE;
        result = send_locked(command, sizeof(command) - 1u, expected_epoch, RT_FALSE,
                             RT_NULL, 0, RT_TRUE);
        start = rt_tick_get();
        for (;;)
        {
            flags = rt_hw_interrupt_disable();
            if (disconnect_saw_down || (link_pin_valid() && !link_is_connected()))
                result = RT_EOK;
            else if (result == RT_EOK && rt_tick_get() - start >= DX32_DISCONNECT_WAIT_TICKS)
                result = -RT_ETIMEOUT;
            else if (result == RT_EOK)
            {
                rt_hw_interrupt_enable(flags);
                rt_thread_mdelay(1);
                continue;
            }
            rt_hw_interrupt_enable(flags);
            break;
        }
    }

    flags = rt_hw_interrupt_disable();
    /* Drop control replies and any abandoned old-link bytes. If the peer
     * already reconnected, let the normal epoch transition discard old RX. */
    if (link_epoch == expected_epoch || !link_is_connected())
        bluepill_dx32_discard_rx();
    disconnecting = RT_FALSE;
    rt_hw_interrupt_enable(flags);
    if (locked)
        rt_mutex_release(&tx_lock);
    return result;
}

rt_err_t bluepill_dx32_write_frame(const void *bytes, rt_size_t size, rt_uint32_t expected_epoch,
                                 rt_bool_t (*can_start)(rt_uint32_t), rt_uint32_t owner)
{
    return write_uart(bytes, size, expected_epoch, RT_TRUE, can_start, owner);
}

rt_err_t bluepill_dx32_write_record(const char *record, rt_size_t size)
{
    rt_uint32_t epoch;

    if (!record || !size || record[size - 1] != '\n')
        return -RT_EINVAL;
    if (!bluepill_dx32_link(&epoch))
        return -RT_ENOSYS;
    return write_uart(record, size, epoch, RT_FALSE, 0, 0);
}
