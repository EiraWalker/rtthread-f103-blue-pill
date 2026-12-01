#include <rtthread.h>
#include "env_service.h"
#include "drivers/sc8.h"

static rt_ssize_t read_sensor(const char *name, void *buffer, rt_size_t size)
{
    rt_device_t device = rt_device_find(name);
    rt_ssize_t count;
    rt_err_t result;

    if (device == RT_NULL || device->type != RT_Device_Class_Sensor)
        return -RT_ENOENT;
    /* The two local sensor open/close ops never block. Protect the RT-Thread
     * device reference count across concurrent service calls, not the read. */
    rt_enter_critical();
    result = rt_device_open(device, RT_DEVICE_OFLAG_RDONLY);
    rt_exit_critical();
    if (result != RT_EOK)
        return result;
    count = rt_device_read(device, 0, buffer, size);
    rt_enter_critical();
    result = rt_device_close(device);
    rt_exit_critical();
    if (count < 0)
        return count;
    if (count != (rt_ssize_t)size)
        return -RT_EIO;
    return result;
}

static const char *climate_error(rt_ssize_t result)
{
    switch (result)
    {
    case RT_EOK: return RT_NULL;
    case -RT_ENOENT: return "device not registered";
    case -AHT20_ERR_BUS_UNAVAILABLE: return "swi2c1 unavailable";
    case -AHT20_ERR_NO_ACK: return "no ACK at 0x38";
    case -AHT20_ERR_BUS_LOW: return "I2C bus held low";
    case -AHT20_ERR_STATUS: return "I2C status read failed";
    case -AHT20_ERR_UNCALIBRATED: return "sensor not calibrated";
    case -AHT20_ERR_ALREADY_BUSY: return "sensor already busy";
    case -AHT20_ERR_TRIGGER: return "I2C measurement command failed";
    case -AHT20_ERR_FRAME: return "I2C measurement read failed";
    case -AHT20_ERR_CRC: return "CRC mismatch";
    case -RT_ETIMEOUT: return "measurement timeout";
    default: return "sensor device I/O failed";
    }
}

static const char *co2_error(rt_ssize_t result)
{
    switch (result)
    {
    case RT_EOK: return RT_NULL;
    case -RT_ENOENT: return "device not registered";
    case -SC8_ERR_UART_UNAVAILABLE: return "uart2 unavailable";
    case -SC8_ERR_UART_BUSY: return "uart2 already open";
    case -SC8_ERR_UART_CONFIG: return "uart2 configuration failed";
    case -SC8_ERR_UART_OPEN: return "uart2 open failed";
    case -SC8_ERR_UART_CLOSE: return "uart2 close failed";
    case -SC8_ERR_TX_TIMEOUT: return "transmit timeout";
    case -SC8_ERR_RX_BUSY: return "uart2 receive queue busy";
    case -SC8_ERR_RECEIVE: return "uart2 receive failed";
    case -SC8_ERR_CRC: return "bad reply CRC";
    case -RT_ETIMEOUT: return "response timeout";
    default: return "sensor device I/O failed";
    }
}

struct env_sample env_sample_once(void)
{
    struct env_sample sample = {0};
    struct sc8_reading co2;

    sample.aht20_error = climate_error(read_sensor(AHT20_DEVICE_NAME, &sample.climate, sizeof(sample.climate)));
    sample.sc8_error = co2_error(read_sensor(SC8_DEVICE_NAME, &co2, sizeof(co2)));
    if (sample.sc8_error == RT_NULL)
        sample.co2_ppm = co2.ppm;
    return sample;
}
