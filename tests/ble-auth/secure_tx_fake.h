/* SPDX-License-Identifier: Apache-2.0 */
#ifndef BLUEPILL_SECURE_TX_FAKE_H
#define BLUEPILL_SECURE_TX_FAKE_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* Host types only, not RT-Thread object layouts. The target clock is 1 kHz. */
typedef intptr_t rt_base_t, rt_err_t;
typedef uintptr_t rt_uintptr_t, rt_ubase_t;
typedef size_t rt_size_t;
typedef int rt_bool_t;
typedef int32_t rt_int32_t;
typedef uint8_t rt_uint8_t;
typedef uint16_t rt_uint16_t;
typedef uint32_t rt_uint32_t, rt_tick_t;

#define RT_NULL NULL
#define RT_FALSE 0
#define RT_TRUE 1
#define RT_EOK 0
#define RT_ERROR 1
#define RT_ETIMEOUT 2
#define RT_EFULL 3
#define RT_ENOSYS 6
#define RT_EBUSY 7
#define RT_EIO 8
#define RT_EINVAL 10
#define RT_EPERM 13
#define RT_IPC_FLAG_FIFO 0
#define RT_IPC_FLAG_PRIO 1
#define RT_IPC_CMD_RESET 0x01
#define RT_IPC_CMD_SET_VLIMIT 0x03
#define RT_WAITING_FOREVER (-1)
#define RT_WAITING_NO 0
#define RT_ALIGN_SIZE 8
#define RT_TICK_PER_SECOND 1000
#define RT_MAIN_THREAD_PRIORITY 10
#define RT_UNUSED(x) ((void)(x))
#define rt_memcpy memcpy
#define rt_memset memset

struct rt_mutex { int initialized, held; };
struct rt_semaphore { unsigned value, max; };
struct rt_thread { void (*entry)(void *); void *arg; };
typedef struct rt_mutex *rt_mutex_t;
typedef struct rt_semaphore *rt_sem_t;
typedef struct rt_thread *rt_thread_t;

rt_err_t rt_mutex_init(rt_mutex_t, const char *, rt_uint8_t);
rt_err_t rt_mutex_detach(rt_mutex_t);
rt_err_t rt_mutex_take(rt_mutex_t, rt_int32_t);
rt_err_t rt_mutex_release(rt_mutex_t);
rt_err_t rt_sem_init(rt_sem_t, const char *, rt_uint32_t, rt_uint8_t);
rt_err_t rt_sem_detach(rt_sem_t);
rt_err_t rt_sem_take(rt_sem_t, rt_int32_t);
rt_err_t rt_sem_trytake(rt_sem_t);
rt_err_t rt_sem_release(rt_sem_t);
rt_err_t rt_sem_control(rt_sem_t, int, void *);
rt_err_t rt_thread_init(rt_thread_t, const char *, void (*)(void *), void *,
                        void *, rt_uint32_t, rt_uint8_t, rt_uint32_t);
rt_err_t rt_thread_startup(rt_thread_t);
rt_err_t rt_thread_detach(rt_thread_t);
rt_thread_t rt_thread_self(void);
rt_err_t rt_thread_mdelay(rt_int32_t);
rt_tick_t rt_tick_get(void);
rt_tick_t rt_tick_from_millisecond(rt_int32_t);
rt_base_t rt_hw_interrupt_disable(void);
void rt_hw_interrupt_enable(rt_base_t);
uint32_t HAL_GetUIDw0(void);
uint32_t HAL_GetUIDw1(void);
uint32_t HAL_GetUIDw2(void);

extern int (*const secure_tx_init)(void);
#define INIT_APP_EXPORT(fn) int (*const secure_tx_init)(void) = fn

#endif
