#include <rtthread.h>
#include "env_service.h"
#include "drivers/aht20.h"
#include "drivers/sc8.h"

static struct env_snapshot latest;
static rt_bool_t has_sample;
static struct rt_thread sampler;
_Alignas(RT_ALIGN_SIZE) static rt_uint8_t sampler_stack[1024];
static rt_tick_t started;
static struct rt_semaphore updated;
static rt_bool_t service_ready;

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
    struct aht20_reading climate;
    struct sc8_reading co2;

    sample.aht20_error = climate_error(read_sensor(AHT20_DEVICE_NAME, &climate, sizeof(climate)));
    if (sample.aht20_error == RT_NULL)
    {
        sample.climate.temp_centi = climate.temp_centi;
        sample.climate.rh_centi = climate.rh_centi;
    }
    sample.sc8_error = co2_error(read_sensor(SC8_DEVICE_NAME, &co2, sizeof(co2)));
    if (sample.sc8_error == RT_NULL)
        sample.co2_ppm = co2.ppm;
    return sample;
}

static void update_snapshot(const struct env_snapshot *sample)
{
    rt_enter_critical();
    latest = *sample;
    has_sample = RT_TRUE;
    rt_exit_critical();
    /* One pending wake is enough: readers always take the newest snapshot. */
    rt_sem_release(&updated);
}

rt_err_t env_service_get_latest(struct env_snapshot *out)
{
    rt_bool_t ready;

    if (out == RT_NULL)
        return -RT_EINVAL;
    rt_enter_critical();
    ready = has_sample;
    if (ready)
        *out = latest;
    rt_exit_critical();
    return ready ? RT_EOK : -RT_EEMPTY;
}

static void sample_periodically(void *argument)
{
    const rt_tick_t interval = rt_tick_from_millisecond(5000);
    rt_tick_t deadline = started, previous = started;
    uint64_t elapsed_ticks = 0;
    struct env_snapshot snapshot = {0};

    RT_UNUSED(argument);
    for (;;)
    {
        rt_tick_t now;

        rt_thread_delay_until(&deadline, interval);
        snapshot.sample = env_sample_once();
        now = rt_tick_get();
        elapsed_ticks += (rt_tick_t)(now - previous);
        previous = now;
#if RT_TICK_PER_SECOND == 1000
        snapshot.elapsed_ms = elapsed_ticks;
#else
        snapshot.elapsed_ms = elapsed_ticks * 1000 / RT_TICK_PER_SECOND;
#endif
        ++snapshot.sequence;
        update_snapshot(&snapshot);
    }
}

int env_service_init(void)
{
    rt_err_t result;

    if (service_ready)
        return RT_EOK;
    result = rt_sem_init(&updated, "envchg", 0, RT_IPC_FLAG_PRIO);
    if (result != RT_EOK)
        return result;
    result = rt_sem_control(&updated, RT_IPC_CMD_SET_VLIMIT, (void *)(rt_uintptr_t)1);
    if (result != RT_EOK)
    {
        rt_sem_detach(&updated);
        return result;
    }
    /* A busy shell must not starve the sampler; sensor I/O blocks on its own locks. */
    result = rt_thread_init(&sampler, "envsamp", sample_periodically, RT_NULL,
                            sampler_stack, sizeof(sampler_stack), RT_MAIN_THREAD_PRIORITY + 1, 5);
    if (result == RT_EOK)
    {
        started = rt_tick_get();
        result = rt_thread_startup(&sampler);
        if (result != RT_EOK)
            rt_thread_detach(&sampler);
    }
    if (result == RT_EOK)
        service_ready = RT_TRUE;
    else
        rt_sem_detach(&updated);
    return result;
}
INIT_ENV_EXPORT(env_service_init);

rt_err_t env_service_wait_update(void)
{
    return service_ready ? rt_sem_take(&updated, RT_WAITING_FOREVER) : -RT_ENOSYS;
}
