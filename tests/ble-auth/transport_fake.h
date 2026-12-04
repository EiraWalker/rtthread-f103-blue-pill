/* SPDX-License-Identifier: Apache-2.0 */
#ifndef BLUEPILL_TRANSPORT_FAKE_H
#define BLUEPILL_TRANSPORT_FAKE_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* Only the members and calls used by dx32_ble.c. These are not target layouts. */
typedef intptr_t rt_base_t, rt_err_t, rt_ssize_t, rt_off_t;
typedef size_t rt_size_t;
typedef int rt_bool_t;
typedef uint8_t rt_uint8_t;
typedef uint16_t rt_uint16_t;
typedef uint32_t rt_uint32_t;
typedef uint32_t rt_tick_t;

#define RT_NULL NULL
#define RT_FALSE 0
#define RT_TRUE 1
#define RT_EOK 0
#define RT_ETIMEOUT 2
#define RT_EFULL 3
#define RT_ENOSYS 6
#define RT_EBUSY 7
#define RT_EIO 8
#define RT_EINVAL 10
#define RT_ENOENT 11
#define RT_EPERM 13
#define RT_UNUSED(x) ((void)(x))
#define rt_memcmp memcmp
#define rt_container_of(p, type, member) ((type *)((char *)(p) - offsetof(type, member)))
#define RT_TICK_PER_SECOND 1000
rt_tick_t rt_tick_get(void);
rt_err_t rt_thread_mdelay(int32_t);

struct rt_completion { rt_bool_t done; };
void rt_completion_init(struct rt_completion *);
rt_err_t rt_completion_wait(struct rt_completion *, int32_t);
void rt_completion_done(struct rt_completion *);

struct rt_mutex { rt_bool_t held; };
#define RT_IPC_FLAG_PRIO 0x01
#define RT_WAITING_FOREVER (-1)
rt_err_t rt_mutex_init(struct rt_mutex *, const char *, rt_uint8_t);
rt_err_t rt_mutex_detach(struct rt_mutex *);
rt_err_t rt_mutex_take(struct rt_mutex *, int32_t);
rt_err_t rt_mutex_release(struct rt_mutex *);

struct rt_device { int type; rt_uint8_t ref_count; };
typedef struct rt_device *rt_device_t;
enum { RT_Device_Class_Char };
struct serial_configure { unsigned baud_rate; };
#define RT_SERIAL_CONFIG_DEFAULT { 115200 }
struct rt_serial_device { struct rt_device parent; void *serial_rx; };
struct rt_serial_rx_fifo { rt_bool_t is_full; };
#define RT_DEVICE_OFLAG_RDWR 0x003
#define RT_DEVICE_FLAG_INT_RX 0x100
#define RT_DEVICE_CTRL_CONFIG 0x03
rt_device_t rt_device_find(const char *);
rt_err_t rt_device_control(rt_device_t, int, void *);
rt_err_t rt_device_open(rt_device_t, rt_uint16_t);
rt_err_t rt_device_set_rx_indicate(rt_device_t, rt_err_t (*)(rt_device_t, rt_size_t));
rt_ssize_t rt_device_read(rt_device_t, rt_off_t, void *, rt_size_t);
rt_ssize_t rt_device_write(rt_device_t, rt_off_t, const void *, rt_size_t);

struct fake_gpio { rt_uint32_t CRL, ODR; };
extern struct fake_gpio fake_gpiob;
#define GPIOB (&fake_gpiob)
#define GPIO_PIN_4 (1U << 4)
typedef struct { rt_uint32_t Pin, Mode, Pull; } GPIO_InitTypeDef;
#define GPIO_MODE_INPUT 0u
#define GPIO_PULLUP 1u
#define GPIO_PULLDOWN 2u
void HAL_GPIO_Init(struct fake_gpio *, GPIO_InitTypeDef *);

struct fake_usart { volatile rt_uint32_t SR, DR, CR1; };
extern struct fake_usart fake_usart3;
#define USART3 (&fake_usart3)
#define USART_SR_PE (1U << 0)
#define USART_SR_FE (1U << 1)
#define USART_SR_NE (1U << 2)
#define USART_SR_ORE (1U << 3)
#define USART_SR_RXNE (1U << 5)
#define USART_SR_TC (1U << 6)
#define USART_SR_TXE (1U << 7)
#define USART_CR1_TE (1U << 3)
#define USART_CR1_RXNEIE (1U << 5)
#define USART_CR1_TCIE (1U << 6)
#define USART_CR1_TXEIE (1U << 7)
#define USART_CR1_UE (1U << 13)

struct fake_exti { volatile rt_uint32_t PR; };
extern struct fake_exti fake_exti;
#define EXTI (&fake_exti)
#define EXTI4_IRQn 10
rt_uint32_t NVIC_GetActive(int);
#define GET_PIN(port, n) (16 * (#port[0] - 'A') + (n))
#define PIN_HIGH 1
#define PIN_LOW 0
#define PIN_IRQ_MODE_RISING_FALLING 2
#define PIN_IRQ_ENABLE 1

rt_err_t rt_pin_attach_irq(rt_base_t, rt_uint8_t, void (*)(void *), void *);
rt_err_t rt_pin_detach_irq(rt_base_t);
rt_err_t rt_pin_irq_enable(rt_base_t, rt_uint8_t);

rt_ssize_t rt_pin_read(rt_base_t);
rt_base_t rt_hw_interrupt_disable(void);
void rt_hw_interrupt_enable(rt_base_t);

extern int (*const fixture_device_init)(void);
#define INIT_DEVICE_EXPORT(fn) int (*const fixture_device_init)(void) = fn

#endif
