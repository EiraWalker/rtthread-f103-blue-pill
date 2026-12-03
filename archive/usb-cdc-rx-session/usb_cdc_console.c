/*
 * Copyright (c) 2026, Blue Pill USB CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent Blue Pill Nano USB CDC integration
 */
#include <board.h>
#include <rtthread.h>
#include <rthw.h>

#include "tusb.h"
#include "device/dcd.h"
#include "usb_cdc_console.h"

#define USB_WORKER_STACK_SIZE 1536
#define USB_WORKER_PRIORITY   (FINSH_THREAD_PRIORITY - 1)
#define USB_DETACH_MS         25
#define USB_IRQ_PRIORITY      5
#define USB_PACKET_SIZE       64

static struct rt_thread usb_thread;
rt_align(RT_ALIGN_SIZE)
static uint8_t usb_stack[USB_WORKER_STACK_SIZE];
static uint8_t usb_rx_buf[256];
static uint8_t usb_tx_buf[2048];
static tu_fifo_t usb_rx = TU_FIFO_INIT(usb_rx_buf, sizeof(usb_rx_buf), uint8_t, false);
static tu_fifo_t usb_tx = TU_FIFO_INIT(usb_tx_buf, sizeof(usb_tx_buf), uint8_t, false);
static bool usb_active;
static bool handoff_pending;
static bool tx_dropped;
/* Worker-only session state. Some hosts transfer data without asserting DTR. */
static bool rx_session;
static bool dtr_was_asserted;

/* STM32F103 FSDEV has no internal D+ pull-up switch. Hold PA12 low
 * before enabling the peripheral, then let the board pull-up announce it. */
void dcd_disconnect(uint8_t rhport)
{
    (void)rhport;
    GPIOA->BRR = GPIO_PIN_12;
    MODIFY_REG(GPIOA->CRH, GPIO_CRH_CNF12 | GPIO_CRH_MODE12, GPIO_CRH_MODE12_1);
}

void dcd_connect(uint8_t rhport)
{
    (void)rhport;
    MODIFY_REG(GPIOA->CRH, GPIO_CRH_CNF12 | GPIO_CRH_MODE12, GPIO_CRH_CNF12_0);
}

void USB_HP_CAN1_TX_IRQHandler(void)
{
    tud_int_handler(0);
}

void USB_LP_CAN1_RX0_IRQHandler(void)
{
    tud_int_handler(0);
}

void USBWakeUp_IRQHandler(void)
{
    EXTI->PR = EXTI_PR_PR18;
    tud_int_handler(0);
}

uint32_t tusb_time_millis_api(void)
{
    /* This BSP configures RT-Thread SysTick at exactly 1 kHz. */
    TU_VERIFY_STATIC(RT_TICK_PER_SECOND == 1000, "USB timebase requires a 1 ms RT tick");
    return rt_tick_get();
}

/* TinyUSB is called only by its worker and its IRQs. The app FIFOs cross
 * the worker and Nano console contexts; keep each IRQ lock short. */
static void set_usb_active(bool active)
{
    rt_base_t level = rt_hw_interrupt_disable();
    if (usb_active != active)
    {
        tu_fifo_clear(&usb_rx);
        tu_fifo_clear(&usb_tx);
        bluepill_uart_console_discard_rx();
        tx_dropped = false;
        usb_active = active;
        handoff_pending = true;
    }
    rt_hw_interrupt_enable(level);
}

bool bluepill_usb_cdc_getchar(int *ch)
{
    uint8_t byte;
    rt_base_t level = rt_hw_interrupt_disable();
    bool active = usb_active || handoff_pending;
    *ch = usb_active && !handoff_pending && tu_fifo_read(&usb_rx, &byte) ? byte : -1;
    rt_hw_interrupt_enable(level);
    return active;
}

bool bluepill_usb_cdc_takeover(void)
{
    rt_base_t level = rt_hw_interrupt_disable();
    bool pending = handoff_pending;
    handoff_pending = false;
    rt_hw_interrupt_enable(level);
    return pending;
}

bool bluepill_usb_cdc_output(const char *str)
{
    rt_base_t level = rt_hw_interrupt_disable();
    bool active = usb_active;
    rt_hw_interrupt_enable(level);
    if (!active)
    {
        return false;
    }

    while (*str)
    {
        uint8_t byte = (uint8_t)*str++;
        level = rt_hw_interrupt_disable();
        if (!usb_active || handoff_pending)
        {
            rt_hw_interrupt_enable(level);
            break;
        }
        if (tx_dropped || tu_fifo_remaining(&usb_tx) < (byte == '\n' ? 2 : 1))
        {
            tx_dropped = true;
            rt_hw_interrupt_enable(level);
            break;
        }
        if (byte == '\n')
        {
            uint8_t cr = '\r';
            tu_fifo_write(&usb_tx, &cr);
        }
        tu_fifo_write(&usb_tx, &byte);
        rt_hw_interrupt_enable(level);
    }
    return true;
}

void tud_cdc_line_state_cb(uint8_t itf, bool dtr, bool rts)
{
    (void)itf;
    (void)rts;
    if (!dtr && dtr_was_asserted)
    {
        rx_session = false;
        set_usb_active(false);
        tud_cdc_write_clear();
        tud_cdc_read_flush();
    }
    dtr_was_asserted = dtr;
}

static void reset_usb_session(void)
{
    rx_session = false;
    dtr_was_asserted = false;
    set_usb_active(false);
}

void tud_mount_cb(void)
{
    reset_usb_session();
}

void tud_umount_cb(void)
{
    reset_usb_session();
}

static void service_cdc(void)
{
    uint8_t packet[USB_PACKET_SIZE];
    if (!tud_cdc_ready())
    {
        set_usb_active(false);
        return;
    }

    /* Claim USB on the first actual input, without dropping that packet. */
    if (tud_cdc_available())
    {
        rx_session = true;
    }
    bool active = tud_cdc_connected() || rx_session;
    set_usb_active(active);
    if (!active)
    {
        return;
    }

    rt_base_t level = rt_hw_interrupt_disable();
    uint16_t room = tu_fifo_remaining(&usb_rx);
    rt_hw_interrupt_enable(level);
    uint16_t count = room ? tud_cdc_read(packet, tu_min16(room, sizeof(packet))) : 0;
    if (count)
    {
        level = rt_hw_interrupt_disable();
        tu_fifo_write_n(&usb_rx, packet, count);
        rt_hw_interrupt_enable(level);
    }

    level = rt_hw_interrupt_disable();
    count = tu_fifo_peek_n(&usb_tx, packet, sizeof(packet));
    rt_hw_interrupt_enable(level);
    if (count)
    {
        count = tud_cdc_write(packet, count);
        level = rt_hw_interrupt_disable();
        tu_fifo_advance_read_pointer(&usb_tx, count);
        rt_hw_interrupt_enable(level);
    }
    else
    {
        static const char notice[] = "\r\n[USB output truncated]\r\n";
        if (tud_cdc_write_available() >= sizeof(notice) - 1)
        {
            level = rt_hw_interrupt_disable();
            bool send_notice = tx_dropped;
            tx_dropped = false;
            rt_hw_interrupt_enable(level);
            if (send_notice)
            {
                tud_cdc_write(notice, sizeof(notice) - 1);
            }
        }
    }
    tud_cdc_write_flush();
}

static void bluepill_usb_cdc_thread(void *parameter)
{
    (void)parameter;

    /* Board clock: 8 MHz HSE x 9 PLL / 1.5 USB divider. */
    if (HAL_RCCEx_GetPeriphCLKFreq(RCC_PERIPHCLK_USB) != 48000000U)
    {
        rt_kprintf("USB CDC: expected 48 MHz USB clock\n");
        return;
    }

    __HAL_RCC_GPIOA_CLK_ENABLE();
    GPIO_InitTypeDef dm = {.Pin = GPIO_PIN_11, .Mode = GPIO_MODE_INPUT, .Pull = GPIO_NOPULL};
    HAL_GPIO_Init(GPIOA, &dm);
    dcd_disconnect(0);
    rt_thread_mdelay(USB_DETACH_MS);

    NVIC_SetPriority(USB_HP_CAN1_TX_IRQn, USB_IRQ_PRIORITY);
    NVIC_SetPriority(USB_LP_CAN1_RX0_IRQn, USB_IRQ_PRIORITY);
    NVIC_SetPriority(USBWakeUp_IRQn, USB_IRQ_PRIORITY);
    __HAL_RCC_USB_CLK_ENABLE();
    const tud_cdc_configure_t cdc_cfg = {0};
    tud_cdc_configure(&cdc_cfg);
    const tusb_rhport_init_t port = { .role = TUSB_ROLE_DEVICE, .speed = TUSB_SPEED_FULL };
    if (!tusb_init(0, &port))
    {
        dcd_disconnect(0);
        __HAL_RCC_USB_CLK_DISABLE();
        rt_kprintf("USB CDC: initialization failed\n");
        return;
    }

    while (1)
    {
        tud_task_ext(0, false);
        service_cdc();
        rt_thread_mdelay(1);
    }
}

static int bluepill_usb_cdc_init(void)
{
    rt_err_t result = rt_thread_init(&usb_thread, "usbcdc", bluepill_usb_cdc_thread, RT_NULL,
                                     usb_stack, sizeof(usb_stack), USB_WORKER_PRIORITY, 10);
    return result == RT_EOK ? rt_thread_startup(&usb_thread) : result;
}
INIT_DEVICE_EXPORT(bluepill_usb_cdc_init);
