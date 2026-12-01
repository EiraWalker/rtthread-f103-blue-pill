#include <rtthread.h>
#include <rtdevice.h>
#include "sc8.h"

#define SC8_REPLY_SIZE 14U
#define SC8_RX_DRAIN_TIMEOUT_MS 30
#define SC8_TX_TIMEOUT_MS 30
#define SC8_REPLY_TIMEOUT_MS 1000

static struct rt_device sc8_device;
static struct rt_mutex sc8_lock;
static const uint8_t sc8_request[] = {0x64, 0x69, 0x03, 0x5e, 0x4e};

static uint16_t sc8_crc16(const uint8_t *data, unsigned int size)
{
    uint16_t crc = 0xffffU;
    unsigned int i;
    while (size-- != 0)
    {
        crc ^= *data++;
        for (i = 0; i < 8U; ++i)
            crc = (uint16_t)((crc >> 1) ^ ((crc & 1U) ? 0xa001U : 0U));
    }
    return crc;
}

static rt_err_t discard_old_rx(rt_device_t uart)
{
    uint8_t bytes[SC8_REPLY_SIZE];
    const rt_tick_t started = rt_tick_get();
    const rt_tick_t timeout = rt_tick_from_millisecond(SC8_RX_DRAIN_TIMEOUT_MS);
    rt_ssize_t count;

    /* Never interpret bytes already queued before the new query. */
    do
    {
        count = rt_device_read(uart, 0, bytes, sizeof(bytes));
        if (count <= 0)
            return count == 0 ? RT_EOK : -SC8_ERR_RECEIVE;
    } while ((rt_tick_t)(rt_tick_get() - started) < timeout);
    return -SC8_ERR_RX_BUSY;
}

static rt_err_t transmit_query(rt_device_t uart)
{
    const rt_tick_t started = rt_tick_get();
    const rt_tick_t timeout = rt_tick_from_millisecond(SC8_TX_TIMEOUT_MS);
    unsigned int i;

    /* Serial V1 uses the BSP's bounded polling TX. Check our budget between
     * bytes so that at most one low-level completion wait can overrun it. */
    for (i = 0; i < sizeof(sc8_request); ++i)
    {
        if ((rt_tick_t)(rt_tick_get() - started) >= timeout ||
            rt_device_write(uart, 0, &sc8_request[i], 1) != 1)
            return -SC8_ERR_TX_TIMEOUT;
    }
    return (rt_tick_t)(rt_tick_get() - started) < timeout ? RT_EOK : -SC8_ERR_TX_TIMEOUT;
}

static rt_err_t receive_query_reply(rt_device_t uart, struct sc8_reading *reading)
{
    uint8_t frame[SC8_REPLY_SIZE], bytes[SC8_REPLY_SIZE];
    unsigned int used = 0;
    rt_bool_t bad_crc = RT_FALSE;
    const rt_tick_t started = rt_tick_get();
    const rt_tick_t timeout = rt_tick_from_millisecond(SC8_REPLY_TIMEOUT_MS);

    while ((rt_tick_t)(rt_tick_get() - started) < timeout)
    {
        const rt_ssize_t count = rt_device_read(uart, 0, bytes, sizeof(bytes));
        rt_ssize_t i;
        if (count < 0)
            return -SC8_ERR_RECEIVE;
        if (count == 0)
        {
            rt_thread_delay(1); /* Interrupt RX preserves bytes while we wait. */
            continue;
        }
        for (i = 0; i < count; ++i)
        {
            uint16_t expected;

            /* Discard partial/unsolicited frames without losing the next query reply. */
            if (used == sizeof(frame))
            {
                rt_memmove(frame, frame + 1, sizeof(frame) - 1U);
                --used;
            }
            frame[used++] = bytes[i];
            if (used != sizeof(frame) || frame[0] != sc8_request[0] ||
                frame[1] != sc8_request[1] || frame[2] != sc8_request[2])
                continue;
            expected = (uint16_t)((uint16_t)frame[12] | ((uint16_t)frame[13] << 8));
            if (sc8_crc16(frame, 12) != expected)
            {
                bad_crc = RT_TRUE;
                continue;
            }
            if ((rt_tick_t)(rt_tick_get() - started) >= timeout)
                break;
            reading->ppm = (unsigned int)frame[4] | ((unsigned int)frame[5] << 8);
            return RT_EOK;
        }
    }
    return bad_crc ? -SC8_ERR_CRC : -RT_ETIMEOUT;
}

static rt_err_t sc8_query(struct sc8_reading *reading)
{
    struct serial_configure config = RT_SERIAL_CONFIG_DEFAULT;
    rt_device_t uart = rt_device_find("uart2");
    rt_err_t result, closed;

    if (uart == RT_NULL || uart->type != RT_Device_Class_Char)
        return -SC8_ERR_UART_UNAVAILABLE;
    if (uart->ref_count != 0)
        return -SC8_ERR_UART_BUSY;
    config.baud_rate = BAUD_RATE_9600;
    config.data_bits = DATA_BITS_8;
    config.parity = PARITY_NONE;
    config.stop_bits = STOP_BITS_1;
    /* V1 applies this preset on the first open; configure before RX is enabled. */
    if (rt_device_control(uart, RT_DEVICE_CTRL_CONFIG, &config) != RT_EOK)
        return -SC8_ERR_UART_CONFIG;
    if (rt_device_open(uart, RT_DEVICE_OFLAG_RDWR | RT_DEVICE_FLAG_INT_RX) != RT_EOK)
        return -SC8_ERR_UART_OPEN;

    result = discard_old_rx(uart);
    if (result == RT_EOK)
        result = transmit_query(uart);
    if (result == RT_EOK)
        result = receive_query_reply(uart, reading);
    closed = rt_device_close(uart);
    return result == RT_EOK && closed != RT_EOK ? -SC8_ERR_UART_CLOSE : result;
}

static rt_err_t sc8_open(rt_device_t dev, rt_uint16_t oflag)
{
    if (oflag != RT_DEVICE_OFLAG_RDONLY)
        return -RT_EINVAL;
    dev->open_flag = RT_DEVICE_OFLAG_RDONLY;
    return RT_EOK;
}

static rt_ssize_t sc8_read(rt_device_t dev, rt_off_t pos, void *buffer, rt_size_t size)
{
    struct sc8_reading reading;
    rt_err_t result;

    RT_UNUSED(dev);
    if (pos != 0 || buffer == RT_NULL || size != sizeof(reading))
        return -RT_EINVAL;
    result = rt_mutex_take(&sc8_lock, RT_WAITING_FOREVER);
    if (result != RT_EOK)
        return result;
    result = sc8_query(&reading);
    rt_mutex_release(&sc8_lock);
    if (result != RT_EOK)
        return result;
    rt_memcpy(buffer, &reading, sizeof(reading));
    return sizeof(reading);
}

static const struct rt_device_ops sc8_ops =
{
    .open = sc8_open,
    .read = sc8_read,
};

static int sc8_register(void)
{
    rt_err_t result = rt_mutex_init(&sc8_lock, SC8_DEVICE_NAME, RT_IPC_FLAG_PRIO);

    if (result != RT_EOK)
        return result;
    sc8_device.type = RT_Device_Class_Sensor;
    sc8_device.ops = &sc8_ops;
    result = rt_device_register(&sc8_device, SC8_DEVICE_NAME, RT_DEVICE_FLAG_RDONLY);
    if (result != RT_EOK)
        rt_mutex_detach(&sc8_lock);
    return result;
}
INIT_DEVICE_EXPORT(sc8_register);
