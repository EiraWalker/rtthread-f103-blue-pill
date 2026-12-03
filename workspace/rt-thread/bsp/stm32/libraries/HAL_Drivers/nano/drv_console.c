/*
 * Copyright (c) 2006-2021, RT-Thread Development Team
 *
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2023-11-30     Meco Man     First version
 */

#include <board.h>
#include <rtthread.h>
#include <drv_common.h>
#ifdef BSP_NANO_ST_USB_CDC
#include <st_cdc_console.h>
#endif

static UART_HandleTypeDef console_uart;

#ifdef BSP_NANO_USART1_RX_IRQ
/* Keep a complete MSH input line while the console thread is asleep. */
#define CONSOLE_RX_CAPACITY 128u
static volatile uint8_t console_rx[CONSOLE_RX_CAPACITY];
static volatile unsigned int console_rx_write;
static volatile unsigned int console_rx_read;

#ifdef BSP_NANO_ST_USB_CDC
/* Called with interrupts masked at the shell transport boundary. */
void bluepill_st_uart_discard_rx(void)
{
    console_rx_read = console_rx_write;
}
#endif

void USART1_IRQHandler(void)
{
    uint32_t status = USART1->SR;
    if (status & (USART_SR_RXNE | USART_SR_ORE))
    {
        uint8_t byte = (uint8_t)USART1->DR; /* SR then DR clears ORE on STM32F1 */
        unsigned int write = console_rx_write;
        unsigned int next = (write + 1u) % CONSOLE_RX_CAPACITY;
        if ((status & USART_SR_RXNE) && next != console_rx_read)
        {
            console_rx[write] = byte;
            console_rx_write = next;
        }
    }
}
#endif

void rt_hw_console_init(void)
{
#ifdef USART1
    if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart1") == 0)
    {
        console_uart.Instance = USART1;
    }
#endif /* USART1 */
#ifdef USART2
    else if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart2") == 0)
    {
        console_uart.Instance = USART2;
    }
#endif /* USART2 */
#ifdef USART3
    else if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart3") == 0)
    {
        console_uart.Instance = USART3;
    }
#endif /* USART3 */
#ifdef UART4
    else if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart4") == 0)
    {
        console_uart.Instance = UART4;
    }
#endif /* UART4 */
#ifdef UART5
    else if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart5") == 0)
    {
        console_uart.Instance = UART5;
    }
#endif /* UART5 */
#ifdef USART6
    else if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart6") == 0)
    {
        console_uart.Instance = USART6;
    }
#endif /* USART6 */
#ifdef UART7
    else if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart7") == 0)
    {
        console_uart.Instance = UART7;
    }
#endif /* USART7 */
#ifdef UART8
    else if (rt_strcmp(RT_CONSOLE_DEVICE_NAME, "uart8") == 0)
    {
        console_uart.Instance = UART8;
    }
#endif /* USART8 */
    else
    {
        RT_ASSERT(0);
    }
    console_uart.Init.BaudRate = 115200;
    console_uart.Init.WordLength = UART_WORDLENGTH_8B;
    console_uart.Init.StopBits = UART_STOPBITS_1;
    console_uart.Init.Parity = UART_PARITY_NONE;
    console_uart.Init.Mode = UART_MODE_TX_RX;
    console_uart.Init.HwFlowCtl = UART_HWCONTROL_NONE;
    if (HAL_UART_Init(&console_uart) != HAL_OK)
    {
        Error_Handler();
    }
#ifdef BSP_NANO_USART1_RX_IRQ
    HAL_NVIC_SetPriority(USART1_IRQn, 5, 0);
    HAL_NVIC_EnableIRQ(USART1_IRQn);
    __HAL_UART_ENABLE_IT(&console_uart, UART_IT_RXNE);
#endif
}

void rt_hw_console_output(const char *str)
{
    rt_size_t i = 0, size = 0;
    char a = '\r';

#ifdef BSP_NANO_ST_USB_CDC
    if (bluepill_st_cdc_console_output(str))
        return;
#endif

    __HAL_UNLOCK(&console_uart);

    size = rt_strlen(str);
    for (i = 0; i < size; i++)
    {
        if (*(str + i) == '\n')
        {
            HAL_UART_Transmit(&console_uart, (uint8_t *)&a, 1, 1);
        }
        HAL_UART_Transmit(&console_uart, (uint8_t *)(str + i), 1, 1);
    }
}

signed char rt_hw_console_getchar(void)
{
#ifdef BSP_NANO_ST_USB_CDC
    int usb = bluepill_st_cdc_console_poll();
    if (usb != ST_CDC_INPUT_UART)
    {
        if (usb < 0)
            rt_thread_mdelay(1);
        return (signed char)usb;
    }
#endif
#ifdef BSP_NANO_USART1_RX_IRQ
    unsigned int read = console_rx_read;
    if (read == console_rx_write)
    {
        rt_thread_mdelay(1);
        return -1;
    }
    uint8_t byte = console_rx[read];
    console_rx_read = (read + 1u) % CONSOLE_RX_CAPACITY;
    return (signed char)byte;
#else
    int ch = -1;

    if (HAL_UART_Receive(&console_uart, (uint8_t *)&ch, 1, 0) != HAL_OK)
    {
        ch = -1;
        rt_thread_mdelay(10);
    }
    return ch;
#endif
}
