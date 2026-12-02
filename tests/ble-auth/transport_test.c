/* SPDX-License-Identifier: Apache-2.0 */
#include "transport_fake.h"
#include "dx32_ble.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #expr); \
    exit(EXIT_FAILURE); \
} } while (0)

static struct rt_serial_rx_fifo fifo;
static struct rt_serial_device uart = { { RT_Device_Class_Char, 0 }, &fifo };
struct fake_gpio fake_gpiob;
struct fake_usart fake_usart3;
struct fake_exti fake_exti;
#define TX_IRQS (USART_CR1_TXEIE | USART_CR1_TCIE)
#define NO_DR_WRITE 0x100u
static struct rt_mutex *tx_mutex;
static rt_base_t irq_depth;
static rt_tick_t ticks;
static unsigned link_high;
static void (*edge)(void *);
static unsigned char wire[256];
static size_t wire_len, write_calls, verified_len;
static size_t fill_after_byte, stall_after_byte, error_after_byte, edge_after_byte;
static size_t invalid_pin_after_byte;
static rt_err_t (*rx_callback)(rt_device_t, rt_size_t);
static unsigned wakes, start_checks, completions, tc_events, timeouts;
static rt_bool_t can_send, revoke_on_lock, revoke_before_irq, revoke_on_byte;
static rt_bool_t in_uart_irq, exti_active, hold_tc, tc_at_deadline, rx_after_admit;
static rt_bool_t saturate_rx, edge_active_instead_of_pending;

rt_device_t rt_device_find(const char *name)
{
    CHECK(strcmp(name, "uart3") == 0);
    return &uart.parent;
}

rt_err_t rt_device_control(rt_device_t dev, int cmd, void *arg)
{
    CHECK(dev == &uart.parent && cmd == RT_DEVICE_CTRL_CONFIG && arg);
    return RT_EOK;
}

rt_err_t rt_device_open(rt_device_t dev, rt_uint16_t flags)
{
    CHECK(dev == &uart.parent && flags == (RT_DEVICE_OFLAG_RDWR | RT_DEVICE_FLAG_INT_RX));
    ++dev->ref_count;
    USART3->CR1 = USART_CR1_UE | USART_CR1_TE | USART_CR1_RXNEIE;
    USART3->SR = USART_SR_TXE | USART_SR_TC;
    USART3->DR = NO_DR_WRITE;
    return RT_EOK;
}

rt_err_t rt_device_set_rx_indicate(rt_device_t dev, rt_err_t (*callback)(rt_device_t, rt_size_t))
{
    CHECK(dev == &uart.parent && callback && irq_depth);
    rx_callback = callback;
    return RT_EOK;
}

rt_err_t rt_mutex_init(struct rt_mutex *mutex, const char *name, rt_uint8_t flag)
{
    CHECK(strcmp(name, "dx32tx") == 0 && flag == RT_IPC_FLAG_PRIO);
    tx_mutex = mutex;
    return RT_EOK;
}

rt_err_t rt_mutex_detach(struct rt_mutex *mutex) { (void)mutex; abort(); }

rt_err_t rt_mutex_take(struct rt_mutex *mutex, int32_t timeout)
{
    CHECK(mutex == tx_mutex && !mutex->held && !irq_depth && timeout == RT_WAITING_FOREVER);
    mutex->held = RT_TRUE;
    if (revoke_on_lock)
        can_send = RT_FALSE;
    return RT_EOK;
}

rt_err_t rt_mutex_release(struct rt_mutex *mutex)
{
    CHECK(mutex == tx_mutex && mutex->held && !irq_depth);
    CHECK(!(USART3->CR1 & TX_IRQS) && (USART3->CR1 & USART_CR1_RXNEIE));
    mutex->held = RT_FALSE;
    return RT_EOK;
}

rt_err_t rt_pin_attach_irq(rt_base_t pin, rt_uint8_t mode, void (*fn)(void *), void *arg)
{
    CHECK(pin == GET_PIN(B, 4) && mode == PIN_IRQ_MODE_RISING_FALLING && fn && !arg);
    edge = fn;
    return RT_EOK;
}

rt_err_t rt_pin_irq_enable(rt_base_t pin, rt_uint8_t enabled)
{
    CHECK(pin == GET_PIN(B, 4) && enabled == PIN_IRQ_ENABLE && edge);
    return RT_EOK;
}

rt_err_t rt_pin_detach_irq(rt_base_t pin) { (void)pin; abort(); }

void rt_pin_mode(rt_base_t pin, rt_uint8_t mode)
{
    CHECK(pin == GET_PIN(B, 4) && mode == PIN_MODE_INPUT_PULLDOWN);
    GPIOB->CRL = 8U << 16;
    GPIOB->ODR = 0;
}

rt_ssize_t rt_pin_read(rt_base_t pin)
{
    CHECK(pin == GET_PIN(B, 4) && irq_depth);
    return link_high;
}

rt_base_t rt_hw_interrupt_disable(void) { return irq_depth++; }
void rt_hw_interrupt_enable(rt_base_t saved)
{
    CHECK(irq_depth == saved + 1);
    if (in_uart_irq && USART3->DR != NO_DR_WRITE)
    {
        CHECK(!saved && tx_mutex->held && (USART3->SR & USART_SR_TXE));
        CHECK(!(USART3->SR & USART_SR_RXNE) && wire_len < sizeof(wire));
        wire[wire_len++] = (unsigned char)USART3->DR;
        ++write_calls;
        USART3->DR = NO_DR_WRITE;
        USART3->SR &= ~(USART_SR_TXE | USART_SR_TC);
        if (revoke_on_byte)
            can_send = RT_FALSE;
        if (write_calls == fill_after_byte)
            USART3->SR |= USART_SR_RXNE;
        if (write_calls == error_after_byte)
            USART3->SR |= USART_SR_RXNE | USART_SR_FE;
        if (write_calls == edge_after_byte)
        {
            if (edge_active_instead_of_pending)
                exti_active = RT_TRUE; /* HAL cleared PR but hasn't called the edge callback yet. */
            else
                EXTI->PR |= GPIO_PIN_4; /* coalesced down/up before EXTI runs */
        }
        if (write_calls == invalid_pin_after_byte)
            GPIOB->ODR |= GPIO_PIN_4;
    }
    irq_depth = saved;
}

rt_tick_t rt_tick_get(void) { return ticks; }

rt_uint32_t NVIC_GetActive(int irq_number)
{
    CHECK(irq_number == EXTI4_IRQn && irq_depth);
    return exti_active;
}

rt_ssize_t rt_device_read(rt_device_t dev, rt_off_t pos, void *data, rt_size_t len)
{
    CHECK(dev == &uart.parent && pos == 0 && irq_depth && len);
    if (!fifo.is_full)
        return 0;
    *(unsigned char *)data = 0x5a;
    fifo.is_full = RT_FALSE; /* a successful Serial V1 read clears is_full */
    return 1;
}

rt_ssize_t rt_device_write(rt_device_t dev, rt_off_t pos, const void *data, rt_size_t len)
{
    (void)dev; (void)pos; (void)data; (void)len;
    CHECK(!"DX32 TX must not fall back to polling");
    return 0;
}

static void irq(void)
{
    rt_uint32_t entry = USART3->SR;
    CHECK(!irq_depth && !in_uart_irq && USART3->DR == NO_DR_WRITE);
    in_uart_irq = RT_TRUE;
    /* Fake the stock Serial V1 RX pass; separately model a full FIFO. */
    if (entry & USART_SR_RXNE)
    {
        CHECK(USART3->CR1 & USART_CR1_RXNEIE);
        if (saturate_rx)
            fifo.is_full = RT_TRUE;
        USART3->SR &= ~(USART_SR_RXNE | USART_SR_FE);
    }
    bluepill_dx32_after_rx_isr(entry);
    CHECK(!irq_depth && USART3->DR == NO_DR_WRITE);
    in_uart_irq = RT_FALSE;
}

void rt_completion_init(struct rt_completion *completion)
{
    CHECK(irq_depth && tx_mutex->held && !(USART3->CR1 & TX_IRQS));
    completion->done = RT_FALSE;
}

void rt_completion_done(struct rt_completion *completion)
{
    CHECK(irq_depth && in_uart_irq && tx_mutex->held && !(USART3->CR1 & TX_IRQS));
    CHECK(!completion->done);
    completion->done = RT_TRUE;
    ++completions;
}

rt_err_t rt_completion_wait(struct rt_completion *completion, int32_t timeout)
{
    CHECK(!irq_depth && tx_mutex->held && timeout > 12 && timeout <= 50);
    CHECK(USART3->CR1 & USART_CR1_TXEIE);
    if (revoke_before_irq)
        can_send = RT_FALSE;

    for (size_t step = 0; !completion->done && step <= sizeof(wire); ++step)
    {
        size_t before = wire_len;
        rt_uint32_t enables = USART3->CR1 & TX_IRQS;
        if (enables == USART_CR1_TXEIE && (!stall_after_byte || write_calls != stall_after_byte))
            USART3->SR |= USART_SR_TXE;
        if ((USART3->SR & USART_SR_RXNE) ||
            ((enables & USART_CR1_TXEIE) && (USART3->SR & USART_SR_TXE)))
            irq();
        else if (enables == USART_CR1_TCIE && !hold_tc)
        {
            /* TXE is already possible, but TC has not yet happened. */
            USART3->SR |= USART_SR_TXE;
            irq();
            CHECK(!completion->done && (USART3->CR1 & TX_IRQS) == USART_CR1_TCIE);
            USART3->SR |= USART_SR_TC;
            if (tc_at_deadline)
                ticks += (rt_tick_t)timeout;
            ++tc_events;
            irq();
            CHECK(completion->done);
        }
        else
        {
            ticks += (rt_tick_t)timeout;
            ++timeouts;
            return -RT_ETIMEOUT;
        }
        CHECK(wire_len - before <= 1);
    }
    CHECK(completion->done);
    return RT_EOK;
}

static void set_link(unsigned high)
{
    CHECK(edge && high != link_high && !irq_depth);
    link_high = high;
    edge(NULL);
}

static rt_uint32_t connected_epoch(void)
{
    rt_uint32_t epoch;
    CHECK(bluepill_dx32_link(&epoch));
    return epoch;
}

static rt_bool_t rx_full(void)
{
    rt_base_t flags = rt_hw_interrupt_disable();
    rt_bool_t full = bluepill_dx32_rx_full();
    rt_hw_interrupt_enable(flags);
    return full;
}

static void expect_wire(const void *data, size_t size)
{
    CHECK(wire_len == verified_len + size);
    CHECK(!size || memcmp(wire + verified_len, data, size) == 0);
    CHECK(!tx_mutex->held && !irq_depth);
    verified_len = wire_len;
}

/* Opaque synthetic records; no codec, secrets, peer or hardware. */
static const unsigned char frame[] = {0x83, 0x00, '\n', 0x8f, 0x23};
static const char telemetry[] = "{\"sample\":17}\n";
#define TELEMETRY_LEN (sizeof(telemetry) - 1)

static rt_err_t test_frame(rt_uint32_t epoch)
{
    return bluepill_dx32_write_frame(frame, sizeof(frame), epoch, 0, 0);
}

static void wake(void)
{
    ++wakes;
}

static rt_bool_t admit(rt_uint32_t owner)
{
    CHECK(owner == 77 && tx_mutex->held && in_uart_irq && irq_depth);
    ++start_checks;
    if (rx_after_admit)
        USART3->SR |= USART_SR_RXNE;
    return can_send;
}

static void record_admission(rt_uint32_t epoch)
{
    can_send = revoke_on_lock = RT_TRUE;
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch, admit, 77) == -RT_EPERM);
    CHECK(start_checks == 1);
    expect_wire(NULL, 0);

    revoke_on_lock = RT_FALSE;
    can_send = revoke_before_irq = RT_TRUE;
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch, admit, 77) == -RT_EPERM);
    CHECK(start_checks == 2);
    expect_wire(NULL, 0);
    revoke_before_irq = RT_FALSE;

    can_send = rx_after_admit = RT_TRUE;
    saturate_rx = RT_TRUE;
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch, admit, 77) == -RT_EFULL);
    CHECK(start_checks == 3);
    expect_wire(NULL, 0);
    rx_after_admit = RT_FALSE;
    saturate_rx = RT_FALSE;
    rt_base_t flags = rt_hw_interrupt_disable();
    bluepill_dx32_discard_rx();
    rt_hw_interrupt_enable(flags);

    can_send = revoke_on_byte = RT_TRUE;
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch, admit, 77) == RT_EOK);
    CHECK(start_checks == 4 && !can_send);
    expect_wire(frame, sizeof(frame));
    revoke_on_byte = RT_FALSE;
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == RT_EOK);
    expect_wire(telemetry, TELEMETRY_LEN);
    puts("PASS record admission: revocation before start sends nothing; after start finishes record");
}

static void rx_saturation(rt_uint32_t epoch)
{
    saturate_rx = RT_TRUE;
    USART3->SR |= USART_SR_RXNE; /* RX fills in the same IRQ as the first TXE. */
    CHECK(test_frame(epoch) == -RT_EFULL && write_calls == 0);
    expect_wire(NULL, 0);
    rt_base_t flags = rt_hw_interrupt_disable();
    bluepill_dx32_discard_rx();
    rt_hw_interrupt_enable(flags);

    fill_after_byte = write_calls + 1; /* RX fills just after the first TX byte. */
    CHECK(test_frame(epoch) == -RT_EFULL);
    expect_wire(frame, sizeof(frame));
    CHECK(rx_full() && connected_epoch() == epoch);

    size_t calls = write_calls;
    CHECK(test_frame(epoch) == -RT_EFULL);
    CHECK(write_calls == calls);
    expect_wire(NULL, 0);

    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == RT_EOK);
    expect_wire(telemetry, TELEMETRY_LEN);
    CHECK(rx_full() && connected_epoch() == epoch);
    flags = rt_hw_interrupt_disable();
    bluepill_dx32_discard_rx();
    rt_hw_interrupt_enable(flags);
    CHECK(!rx_full());
    saturate_rx = RT_FALSE;
    USART3->SR |= USART_SR_RXNE; /* Simultaneous RX with FIFO space is harmless. */
    CHECK(test_frame(epoch) == RT_EOK);
    expect_wire(frame, sizeof(frame));
    puts("PASS RX saturation: complete frame, no new frame, exact LF telemetry on same epoch, post-drain frame");
}

static rt_uint32_t txe_timeout(rt_uint32_t stale_epoch, rt_bool_t frame_first)
{
    rt_uint32_t epoch = connected_epoch();
    CHECK(stale_epoch != epoch);
    size_t prefix = write_calls + 2;
    unsigned previous_timeouts = timeouts;
    stall_after_byte = prefix; /* TXE never returns after the first two bytes. */
    if (frame_first)
        CHECK(test_frame(epoch) == -RT_EIO);
    else
        CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == -RT_EIO);
    CHECK(write_calls == prefix && connected_epoch() == epoch && timeouts == previous_timeouts + 1);
    expect_wire(frame_first ? (const void *)frame : telemetry, 2);
    stall_after_byte = 0;
    USART3->SR |= USART_SR_TXE | USART_SR_TC;
    irq(); /* Delayed IRQ after the job and caller buffer have retired. */
    expect_wire(NULL, 0);

    /* Wrong-epoch traffic must not clear the current epoch's TX fault. */
    CHECK(test_frame(stale_epoch) == -RT_EIO);
    CHECK(test_frame(epoch) == -RT_EIO);
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == -RT_EIO);
    CHECK(write_calls == prefix);
    expect_wire(NULL, 0);

    set_link(0);
    set_link(1);
    rt_uint32_t fresh_epoch = connected_epoch();
    CHECK(fresh_epoch != epoch);
    CHECK(test_frame(epoch) == -RT_EIO);
    CHECK(write_calls == prefix);
    expect_wire(NULL, 0);
    CHECK(test_frame(fresh_epoch) == RT_EOK);
    expect_wire(frame, sizeof(frame));
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == RT_EOK);
    expect_wire(telemetry, TELEMETRY_LEN);
    puts(frame_first ? "PASS auth TXE timeout: exact prefix, both classes blocked, stale reject, both recover"
                     : "PASS telemetry TXE timeout: exact prefix, both classes blocked, stale reject, both recover");
    return epoch;
}

static void rx_line_error(rt_uint32_t epoch)
{
    error_after_byte = write_calls + 1;
    CHECK(test_frame(epoch) == -RT_EFULL);
    expect_wire(frame, sizeof(frame));
    CHECK(test_frame(epoch) == -RT_EFULL);
    expect_wire(NULL, 0);
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == RT_EOK);
    expect_wire(telemetry, TELEMETRY_LEN);
    rt_base_t flags = rt_hw_interrupt_disable();
    bluepill_dx32_discard_rx();
    rt_hw_interrupt_enable(flags);
    CHECK(test_frame(epoch) == RT_EOK);
    expect_wire(frame, sizeof(frame));
    puts("PASS RX line error: lost RX, complete record, telemetry unaffected");
}

static void unhandled_epoch_edge(rt_uint32_t epoch, rt_bool_t active)
{
    edge_active_instead_of_pending = active;
    edge_after_byte = write_calls + 2;
    CHECK(test_frame(epoch) == -RT_EIO);
    CHECK((active ? exti_active : (EXTI->PR & GPIO_PIN_4) != 0) && connected_epoch() == epoch);
    expect_wire(frame, 2);
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == -RT_EIO);
    expect_wire(NULL, 0);

    /* Allow the lower-priority EXTI ISR to run; old epoch still cannot TX. */
    EXTI->PR = 0;
    edge(NULL);
    exti_active = RT_FALSE;
    CHECK(test_frame(epoch) == -RT_EIO);
    expect_wire(NULL, 0);
    CHECK(test_frame(connected_epoch()) == RT_EOK);
    expect_wire(frame, sizeof(frame));
    puts(active ? "PASS active PB4 ISR before epoch publication: stop before the next byte"
                : "PASS coalesced PB4 edge: stop before the next byte and recover on fresh epoch");
}

static void missing_tc(rt_uint32_t epoch)
{
    unsigned previous_completions = completions, previous_tc = tc_events;
    unsigned previous_timeouts = timeouts;
    hold_tc = RT_TRUE;
    CHECK(test_frame(epoch) == -RT_EIO);
    CHECK(completions == previous_completions && tc_events == previous_tc);
    CHECK(timeouts == previous_timeouts + 1);
    expect_wire(frame, sizeof(frame));
    hold_tc = RT_FALSE;
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == -RT_EIO);
    expect_wire(NULL, 0);
    set_link(0);
    set_link(1);
    CHECK(test_frame(connected_epoch()) == RT_EOK);
    CHECK(completions == previous_completions + 1 && tc_events == previous_tc + 1);
    expect_wire(frame, sizeof(frame));
    puts("PASS TC required: TXE alone does not complete; missing final TC faults the epoch");
}

static void partial_frame_with_invalid_pin(rt_uint32_t epoch)
{
    invalid_pin_after_byte = write_calls + 1;
    CHECK(test_frame(epoch) == -RT_EIO);
    expect_wire(frame, 1);
    GPIOB->ODR &= ~GPIO_PIN_4; /* No edge if the radio keeps PB4 high. */
    CHECK(connected_epoch() == epoch);
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == -RT_EIO);
    expect_wire(NULL, 0);
    puts("PASS partial frame: repairing pin configuration without a new epoch does not reopen TX");
}

static void completed_at_deadline(rt_uint32_t epoch)
{
    tc_at_deadline = RT_TRUE;
    CHECK(test_frame(epoch) == RT_EOK);
    expect_wire(frame, sizeof(frame));
    tc_at_deadline = RT_FALSE;
    puts("PASS final TC latched at deadline reports completion, not a partial TX");
}

int main(void)
{
    CHECK(fixture_device_init() == RT_EOK && bluepill_dx32_ready());
    bluepill_dx32_set_wakeup(wake);
    CHECK(rx_callback && rx_callback(&uart.parent, 15) == RT_EOK && wakes == 0);
    CHECK(rx_callback(&uart.parent, 16) == RT_EOK && wakes == 1);
    CHECK(rx_callback(&uart.parent, 17) == RT_EOK && wakes == 1);
    set_link(1);
    CHECK(wakes == 2);
    puts("PASS RX watermark and PB4 edge wake hints");
    rt_uint32_t initial_epoch = connected_epoch();
    rx_saturation(initial_epoch);
    set_link(0);
    set_link(1);
    rt_uint32_t faulted_epoch = txe_timeout(initial_epoch, RT_TRUE);
    (void)txe_timeout(faulted_epoch, RT_FALSE);
    record_admission(connected_epoch());
    rx_line_error(connected_epoch());
    unhandled_epoch_edge(connected_epoch(), RT_FALSE);
    unhandled_epoch_edge(connected_epoch(), RT_TRUE);
    missing_tc(connected_epoch());
    completed_at_deadline(connected_epoch());
    partial_frame_with_invalid_pin(connected_epoch());
    return 0;
}
