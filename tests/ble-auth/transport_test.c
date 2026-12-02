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
static struct rt_mutex *tx_mutex;
static rt_base_t irq_depth;
static unsigned link_high;
static void (*edge)(void *);
static unsigned char wire[128];
static size_t wire_len, write_calls, verified_len;
static size_t fill_on_write, short_on_write;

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
    return RT_EOK;
}

rt_err_t rt_mutex_release(struct rt_mutex *mutex)
{
    CHECK(mutex == tx_mutex && mutex->held && !irq_depth);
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
void rt_hw_interrupt_enable(rt_base_t saved) { CHECK(irq_depth == saved + 1); irq_depth = saved; }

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
    CHECK(dev == &uart.parent && pos == 0 && len == 1 && tx_mutex->held && !irq_depth);
    if (++write_calls == short_on_write)
        return 0;
    CHECK(wire_len < sizeof(wire));
    wire[wire_len++] = *(const unsigned char *)data;
    if (write_calls == fill_on_write)
        fifo.is_full = RT_TRUE;
    return 1;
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

static void rx_saturation(rt_uint32_t epoch)
{
    fill_on_write = write_calls + 1; /* RX fills just after the first TX byte. */
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch) == -RT_EFULL);
    expect_wire(frame, sizeof(frame));
    CHECK(rx_full() && connected_epoch() == epoch);

    size_t calls = write_calls;
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch) == -RT_EFULL);
    CHECK(write_calls == calls);
    expect_wire(NULL, 0);

    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == RT_EOK);
    expect_wire(telemetry, TELEMETRY_LEN);
    CHECK(rx_full() && connected_epoch() == epoch);
    rt_base_t flags = rt_hw_interrupt_disable();
    bluepill_dx32_discard_rx();
    rt_hw_interrupt_enable(flags);
    CHECK(!rx_full());
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch) == RT_EOK);
    expect_wire(frame, sizeof(frame));
    puts("PASS RX saturation: complete frame, no new frame, exact LF telemetry on same epoch, post-drain frame");
}

static rt_uint32_t short_write(rt_uint32_t stale_epoch, rt_bool_t frame_first)
{
    rt_uint32_t epoch = connected_epoch();
    CHECK(stale_epoch != epoch);
    short_on_write = write_calls + 3; /* Third one-byte write returns zero. */
    if (frame_first)
        CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch) == -RT_EIO);
    else
        CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == -RT_EIO);
    CHECK(write_calls == short_on_write && connected_epoch() == epoch);
    expect_wire(frame_first ? (const void *)frame : telemetry, 2);

    /* Wrong-epoch traffic must not clear the current epoch's TX fault. */
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), stale_epoch) == -RT_EIO);
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch) == -RT_EIO);
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == -RT_EIO);
    CHECK(write_calls == short_on_write);
    expect_wire(NULL, 0);

    set_link(0);
    set_link(1);
    rt_uint32_t fresh_epoch = connected_epoch();
    CHECK(fresh_epoch != epoch);
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), epoch) == -RT_EIO);
    CHECK(write_calls == short_on_write);
    expect_wire(NULL, 0);
    CHECK(bluepill_dx32_write_frame(frame, sizeof(frame), fresh_epoch) == RT_EOK);
    expect_wire(frame, sizeof(frame));
    CHECK(bluepill_dx32_write_record(telemetry, TELEMETRY_LEN) == RT_EOK);
    expect_wire(telemetry, TELEMETRY_LEN);
    puts(frame_first ? "PASS auth short write: exact prefix, both classes blocked, stale reject, both recover"
                     : "PASS telemetry short write: exact prefix, both classes blocked, stale reject, both recover");
    return epoch;
}

int main(void)
{
    CHECK(fixture_device_init() == RT_EOK && bluepill_dx32_ready());
    set_link(1);
    rt_uint32_t initial_epoch = connected_epoch();
    rx_saturation(initial_epoch);
    set_link(0);
    set_link(1);
    rt_uint32_t faulted_epoch = short_write(initial_epoch, RT_TRUE);
    (void)short_write(faulted_epoch, RT_FALSE);
    return 0;
}
