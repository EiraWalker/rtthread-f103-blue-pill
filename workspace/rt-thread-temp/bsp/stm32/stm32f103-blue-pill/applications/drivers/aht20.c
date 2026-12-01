#include <rtthread.h>
#include <rtdevice.h>
#include "aht20.h"

#define AHT20_ADDRESS 0x38U
#define AHT20_BUSY 0x80U
#define AHT20_READY_MASK 0x18U
#define AHT20_POLL_LIMIT 5U

static struct rt_device aht20_device;
static struct rt_mutex aht20_lock;

static rt_ssize_t aht20_transfer(struct rt_i2c_bus_device *bus, rt_uint16_t flags,
                                 uint8_t *buffer, rt_uint16_t size)
{
    struct rt_i2c_msg msg = { .addr = AHT20_ADDRESS, .flags = flags, .buf = buffer, .len = size };
    return rt_i2c_transfer(bus, &msg, 1);
}

static uint8_t aht20_crc(const uint8_t *frame)
{
    uint8_t crc = 0xffU;
    unsigned int i, bit;
    for (i = 0; i < 6U; ++i)
    {
        crc ^= frame[i];
        for (bit = 0; bit < 8U; ++bit)
            crc = (uint8_t)((crc << 1) ^ ((crc & 0x80U) ? 0x31U : 0U));
    }
    return crc;
}

static rt_err_t aht20_measure(struct rt_i2c_bus_device *bus, struct aht20_reading *reading)
{
    uint8_t trigger[] = {0xac, 0x33, 0x00};
    uint8_t status, frame[7];
    uint32_t raw_rh, raw_temp;
    rt_ssize_t result;
    unsigned int attempt;

    if (rt_tick_get() < rt_tick_from_millisecond(100))
        rt_thread_mdelay(101); /* Sensor power-up; normally elapsed before the first request. */
    result = aht20_transfer(bus, RT_I2C_RD, &status, 1);
    /* BitOps reports an unsuccessful address phase as EIO, including when
     * a clock fault prevents the device from acknowledging it. */
    if (result == -RT_EIO)
        return -AHT20_ERR_NO_ACK;
    if (result == -RT_ETIMEOUT || result == -RT_EBUSY)
        return -AHT20_ERR_BUS_LOW;
    if (result != 1)
        return -AHT20_ERR_STATUS;
    if ((status & AHT20_READY_MASK) != AHT20_READY_MASK)
        return -AHT20_ERR_UNCALIBRATED;
    if (status & AHT20_BUSY)
        return -AHT20_ERR_ALREADY_BUSY;

    rt_thread_mdelay(11);
    if (aht20_transfer(bus, RT_I2C_WR, trigger, sizeof(trigger)) != 1)
        return -AHT20_ERR_TRIGGER;
    rt_thread_mdelay(81);
    for (attempt = 0; attempt < AHT20_POLL_LIMIT; ++attempt)
    {
        /* Use status, humidity, and temperature from the same conversion. */
        if (aht20_transfer(bus, RT_I2C_RD, frame, sizeof(frame)) != 1)
            return -AHT20_ERR_FRAME;
        if (!(frame[0] & AHT20_BUSY))
            break;
        if (attempt + 1U < AHT20_POLL_LIMIT)
            rt_thread_mdelay(6);
    }
    if (attempt == AHT20_POLL_LIMIT)
        return -RT_ETIMEOUT;
    if (aht20_crc(frame) != frame[6])
        return -AHT20_ERR_CRC;
    if ((frame[0] & AHT20_READY_MASK) != AHT20_READY_MASK)
        return -AHT20_ERR_UNCALIBRATED;

    raw_rh = ((uint32_t)frame[1] << 12) | ((uint32_t)frame[2] << 4) | (frame[3] >> 4);
    raw_temp = ((uint32_t)(frame[3] & 0x0fU) << 16) | ((uint32_t)frame[4] << 8) | frame[5];
    /* Use exact power-of-two scaling and round to hundredths. */
    reading->rh_centi = (unsigned int)(((uint64_t)raw_rh * 10000U + (1U << 19)) >> 20);
    reading->temp_centi = (int)(((uint64_t)raw_temp * 20000U + (1U << 19)) >> 20) - 5000;
    return RT_EOK;
}

static rt_err_t aht20_open(rt_device_t dev, rt_uint16_t oflag)
{
    if (oflag != RT_DEVICE_OFLAG_RDONLY)
        return -RT_EINVAL;
    dev->open_flag = RT_DEVICE_OFLAG_RDONLY;
    return RT_EOK;
}

static rt_ssize_t aht20_read(rt_device_t dev, rt_off_t pos, void *buffer, rt_size_t size)
{
    struct rt_i2c_bus_device *bus;
    struct aht20_reading reading;
    rt_err_t result;

    RT_UNUSED(dev);
    if (pos != 0 || buffer == RT_NULL || size != sizeof(reading))
        return -RT_EINVAL;
    result = rt_mutex_take(&aht20_lock, RT_WAITING_FOREVER);
    if (result != RT_EOK)
        return result;
    bus = rt_i2c_bus_device_find("swi2c1");
    result = bus != RT_NULL ? aht20_measure(bus, &reading) : -AHT20_ERR_BUS_UNAVAILABLE;
    rt_mutex_release(&aht20_lock);
    if (result != RT_EOK)
        return result;
    rt_memcpy(buffer, &reading, sizeof(reading));
    return sizeof(reading);
}

static const struct rt_device_ops aht20_ops =
{
    .open = aht20_open,
    .read = aht20_read,
};

static int aht20_register(void)
{
    rt_err_t result = rt_mutex_init(&aht20_lock, AHT20_DEVICE_NAME, RT_IPC_FLAG_PRIO);

    if (result != RT_EOK)
        return result;
    aht20_device.type = RT_Device_Class_Sensor;
    aht20_device.ops = &aht20_ops;
    result = rt_device_register(&aht20_device, AHT20_DEVICE_NAME, RT_DEVICE_FLAG_RDONLY);
    if (result != RT_EOK)
        rt_mutex_detach(&aht20_lock);
    return result;
}
INIT_DEVICE_EXPORT(aht20_register);
