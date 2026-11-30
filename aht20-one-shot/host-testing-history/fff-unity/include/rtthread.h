#ifndef AHT20_TEST_RTTHREAD_H
#define AHT20_TEST_RTTHREAD_H

#include <stddef.h>
#include <stdint.h>
#define RT_NULL NULL
#define RT_EOK 0
#define RT_ERROR 1
#define RT_ETIMEOUT 2
#define RT_EBUSY 7
#define RT_EIO 8
#define RT_EINVAL 10
uint32_t rt_tick_get(void);
uint32_t rt_tick_from_millisecond(int32_t ms);
long rt_thread_mdelay(int32_t ms);
int rt_kprintf(const char *format, ...);

#endif
