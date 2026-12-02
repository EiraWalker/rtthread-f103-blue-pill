/* SPDX-License-Identifier: Apache-2.0 */
#include "telemetry_service.h"

#ifdef BSP_USING_DX32_PM1AT
#include "ble_service.h"
#include "env_service.h"
#include "dx32_ble.h"

static struct rt_mutex state_lock;
static struct rt_thread sender;
_Alignas(RT_ALIGN_SIZE) static rt_uint8_t sender_stack[1024];
static rt_bool_t ready, enabled, seen_snapshot;
static uint32_t seen_sequence;

static void publish_on_update(void *argument)
{
    RT_UNUSED(argument);
    while (env_service_wait_update() == RT_EOK)
    {
        struct env_snapshot snapshot;

        if (rt_mutex_take(&state_lock, RT_WAITING_FOREVER) != RT_EOK)
            break;
        if (enabled && bluepill_dx32_link(RT_NULL) && env_service_get_latest(&snapshot) == RT_EOK &&
            (!seen_snapshot || seen_sequence != snapshot.sequence))
        {
            seen_snapshot = RT_TRUE;
            seen_sequence = snapshot.sequence;
            /* At most one attempt per generation. A failed/partial write is
             * not replayed; the next update still sends the newest sample. */
            ble_service_send_snapshot(&snapshot);
        }
        rt_mutex_release(&state_lock);
    }
}

rt_err_t telemetry_service_set_enabled(rt_bool_t value)
{
    rt_err_t result;

    if (!ready)
        return -RT_ENOSYS;
    result = rt_mutex_take(&state_lock, RT_WAITING_FOREVER);
    if (result != RT_EOK)
        return result;
    if (value && !enabled)
    {
        struct env_snapshot snapshot;
        /* Re-enabling never replays a snapshot produced while disabled. */
        seen_snapshot = env_service_get_latest(&snapshot) == RT_EOK;
        if (seen_snapshot)
            seen_sequence = snapshot.sequence;
    }
    enabled = value;
    rt_mutex_release(&state_lock);
    return RT_EOK;
}

rt_bool_t telemetry_service_is_enabled(void)
{
    rt_bool_t value;

    if (!ready || rt_mutex_take(&state_lock, RT_WAITING_FOREVER) != RT_EOK)
        return RT_FALSE;
    value = enabled;
    rt_mutex_release(&state_lock);
    return value;
}

static int telemetry_service_init(void)
{
    rt_err_t result;

    if (!bluepill_dx32_ready())
        return -RT_ENOSYS;
    /* env_service_init runs at ENV level, before this APP initializer. */
    result = rt_mutex_init(&state_lock, "airtx", RT_IPC_FLAG_PRIO);
    if (result != RT_EOK)
        return result;
    result = rt_thread_init(&sender, "airtx", publish_on_update, RT_NULL,
                            sender_stack, sizeof(sender_stack), RT_MAIN_THREAD_PRIORITY + 2, 5);
    if (result == RT_EOK)
    {
        result = rt_thread_startup(&sender);
        if (result != RT_EOK)
            rt_thread_detach(&sender);
    }
    if (result != RT_EOK)
        rt_mutex_detach(&state_lock);
    else
        ready = RT_TRUE;
    return result;
}
INIT_APP_EXPORT(telemetry_service_init);
#endif
