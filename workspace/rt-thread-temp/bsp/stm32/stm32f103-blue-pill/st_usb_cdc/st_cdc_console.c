/*
 * Copyright (c) 2026, Blue Pill CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent STM32Cube legacy CDC console
 */
#include <board.h>
#include <rthw.h>
#include <rtthread.h>
#include "usbd_cdc.h"
#include "st_cdc_console.h"

#define RX_SIZE 512u
#define TX_SIZE 2048u
#define USB_IRQ_PRIORITY 5u
#define USB_DETACH_MS 30u
/* Keep headroom above the worker's measured high-water mark. */
#define USB_STACK_SIZE 640u
#define RX_PACKET_SIZE CDC_DATA_FS_OUT_PACKET_SIZE
#define TX_PACKET_SIZE CDC_DATA_FS_IN_PACKET_SIZE

extern USBD_DescriptorsTypeDef st_cdc_descriptors;
uint8_t *st_cdc_get_config(uint16_t *length);
static USBD_HandleTypeDef st_cdc_device;
static USBD_ClassTypeDef st_cdc_class;
static USBD_CDC_HandleTypeDef st_cdc_class_storage;
static PCD_HandleTypeDef st_cdc_pcd;
static struct rt_thread st_cdc_worker;
static uint8_t st_cdc_worker_stack[USB_STACK_SIZE] __attribute__((aligned(8)));
static uint8_t st_cdc_rx_packet[RX_PACKET_SIZE] __attribute__((aligned(4)));
static uint8_t st_cdc_tx_packet[TX_PACKET_SIZE] __attribute__((aligned(4)));
static uint8_t st_cdc_ep0_tail[USB_MAX_EP0_SIZE] __attribute__((aligned(4)));
static uint8_t st_cdc_rx_queue[RX_SIZE];
static uint8_t st_cdc_tx_queue[TX_SIZE];
static uint16_t rx_read, rx_write, tx_read, tx_write;
static bool configured, handoff, rx_armed, tx_dropped;
static uint8_t line_coding[7];
static const uint8_t initial_line_coding[] = {0x00, 0xc2, 0x01, 0x00, 0, 0, 8}; /* 115200 8N1 */

/* PMA offsets in USB bytes, not sparse ARM bus addresses. Reserve 8x8 bytes
 * for BTABLE. EP1 shares one register between the two bulk directions;
 * each direction has its own PMA storage. All endpoints are single buffered. */
static const struct { uint16_t ep, offset, size; } st_cdc_pma[] = {
    {0x00, 0x040, USB_MAX_EP0_SIZE},
    {0x80, 0x080, USB_MAX_EP0_SIZE},
    {CDC_IN_EP, 0x0c0, TX_PACKET_SIZE},
    {CDC_CMD_EP, 0x100, CDC_CMD_PACKET_SIZE},
    {CDC_OUT_EP, 0x108, RX_PACKET_SIZE},
};
_Static_assert(0x108 + RX_PACKET_SIZE <= 512, "PMA exhausted");
_Static_assert(!(RX_SIZE & (RX_SIZE - 1)) && !(TX_SIZE & (TX_SIZE - 1)), "ring capacities must be powers of two");

void *st_cdc_alloc(uint32_t size)
{
    if (size != sizeof(st_cdc_class_storage))
        return NULL;
    memset(&st_cdc_class_storage, 0, sizeof(st_cdc_class_storage));
    st_cdc_class_storage.CmdOpCode = 0xff;
    return &st_cdc_class_storage;
}

void st_cdc_free(void *ptr)
{
    (void)ptr; /* singleton, no heap */
}

/* Called by USB IRQ, or under PRIMASK while running the worker. */
static void _cdc_arm_out_if_room(void)
{
    uint16_t free = (rx_read - rx_write - 1u) & (RX_SIZE - 1u);
    if (!rx_armed && free >= RX_PACKET_SIZE &&
        !st_cdc_pcd.OUT_ep[CDC_OUT_EP].is_stall &&
        st_cdc_device.dev_state == USBD_STATE_CONFIGURED &&
        USBD_CDC_ReceivePacket(&st_cdc_device) == USBD_OK)
        rx_armed = true;
}

static int8_t _cdc_init(void)
{
    rx_read = rx_write = tx_read = tx_write = 0;
    tx_dropped = false;
    memcpy(line_coding, initial_line_coding, sizeof(line_coding));
    USBD_CDC_SetRxBuffer(&st_cdc_device, st_cdc_rx_packet);
    configured = handoff = true;
    rx_armed = true; /* ST CDC Init arms the first OUT after this callback. */
    return USBD_OK;
}

static int8_t _cdc_deinit(void)
{
    configured = rx_armed = false;
    handoff = true;
    rx_read = rx_write = tx_read = tx_write = 0;
    tx_dropped = false;
    return USBD_OK;
}

static int8_t _cdc_control(uint8_t cmd, uint8_t *buf, uint16_t len)
{
    if (len == sizeof(line_coding))
    {
        if (cmd == CDC_SET_LINE_CODING)
            memcpy(line_coding, buf, sizeof(line_coding));
        else if (cmd == CDC_GET_LINE_CODING)
            memcpy(buf, line_coding, sizeof(line_coding));
    }
    /* DTR/RTS and the host's baud setting do not gate this virtual console. */
    return USBD_OK;
}

static int8_t _cdc_receive(uint8_t *buf, uint32_t *len)
{
    rx_armed = false;
    if (*len > RX_PACKET_SIZE || *len > ((rx_read - rx_write - 1u) & (RX_SIZE - 1u)))
        return USBD_FAIL;
    for (uint32_t i = 0; i < *len; ++i)
    {
        st_cdc_rx_queue[rx_write] = buf[i];
        rx_write = (rx_write + 1u) & (RX_SIZE - 1u);
    }
    _cdc_arm_out_if_room();
    return USBD_OK;
}

static USBD_CDC_ItfTypeDef st_cdc_iface = {_cdc_init, _cdc_deinit, _cdc_control, _cdc_receive};

/* The frozen middleware assumes class-specific request lengths are valid.
 * Validate the CDC surface before passing EP0 setup to it. */
bool st_cdc_setup_allowed(const uint8_t *setup, bool class_ready)
{
    uint8_t type = setup[0], request = setup[1];
    uint16_t value = setup[2] | ((uint16_t)setup[3] << 8);
    uint16_t index = setup[4] | ((uint16_t)setup[5] << 8);
    uint16_t length = setup[6] | ((uint16_t)setup[7] << 8);
    if ((type & USB_REQ_TYPE_MASK) == USB_REQ_TYPE_CLASS)
    {
        if (!class_ready || index != 0)
            return false;
        switch (request)
        {
        case CDC_SET_LINE_CODING: return type == 0x21u && value == 0 && length == 7;
        case CDC_GET_LINE_CODING: return type == 0xa1u && value == 0 && length == 7;
        case CDC_SET_CONTROL_LINE_STATE: return type == 0x21u && length == 0;
        case CDC_SEND_BREAK: return type == 0x21u && length == 0;
        default: return false;
        }
    }
    if ((type & USB_REQ_TYPE_MASK) != USB_REQ_TYPE_STANDARD)
        return false;
    switch (type & 0x1fu)
    {
    case USB_REQ_RECIPIENT_DEVICE:
        if (request == USB_REQ_SET_FEATURE || request == USB_REQ_CLEAR_FEATURE)
            return false; /* No remote wake or test-mode features. */
        /* Only string indices 0..2 are implemented in this BSP. */
        return !(request == USB_REQ_GET_DESCRIPTOR && (value >> 8) == USB_DESC_TYPE_STRING && (value & 0xffu) > 2);
    case USB_REQ_RECIPIENT_INTERFACE:
        if (!class_ready || index > 1 || value != 0)
            return false;
        if (request == USB_REQ_SET_INTERFACE)
            return type == 0x01u && length == 0;
        if (request == USB_REQ_GET_INTERFACE)
            return type == 0x81u && length == 1;
        return request == USB_REQ_GET_STATUS && type == 0x81u && length == 2;
    case USB_REQ_RECIPIENT_ENDPOINT:
        if (!class_ready || (index != CDC_IN_EP && index != CDC_OUT_EP && index != CDC_CMD_EP))
            return (index == 0 || index == 0x80) && request == USB_REQ_GET_STATUS &&
                   type == 0x82u && value == 0 && length == 2;
        if (request == USB_REQ_SET_FEATURE || request == USB_REQ_CLEAR_FEATURE)
            return type == 0x02u && value == USB_FEATURE_EP_HALT && length == 0;
        return request == USB_REQ_GET_STATUS && type == 0x82u && value == 0 && length == 2;
    default:
        return false;
    }
}

int bluepill_st_cdc_console_poll(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    int result = ST_CDC_INPUT_NO_DATA;
    if (!handoff)
    {
        if (!configured)
            result = ST_CDC_INPUT_UART;
        else if (rx_read != rx_write)
        {
            result = st_cdc_rx_queue[rx_read];
            rx_read = (rx_read + 1u) & (RX_SIZE - 1u);
        }
    }
    rt_hw_interrupt_enable(key);
    return result;
}

bool bluepill_st_cdc_handoff_pending(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    bool pending = handoff;
    rt_hw_interrupt_enable(key);
    return pending;
}

int bluepill_st_cdc_take_rx_reset(void)
{
    rt_base_t key = rt_hw_interrupt_disable();
    bool pending = handoff;
    if (pending)
        bluepill_st_uart_discard_rx();
    handoff = false;
    rt_hw_interrupt_enable(key);
    return pending;
}

#ifndef BSP_USING_DX32_PM1AT
int rt_hw_console_take_rx_reset(void)
{
    return bluepill_st_cdc_take_rx_reset();
}
#endif

bool bluepill_st_cdc_console_output(const char *str)
{
    rt_base_t key = rt_hw_interrupt_disable();
    bool active = configured;
    rt_hw_interrupt_enable(key);
    if (!active)
        return false;
    while (*str)
    {
        uint8_t c = (uint8_t)*str++;
        key = rt_hw_interrupt_disable();
        if (!configured || handoff || tx_dropped)
        {
            rt_hw_interrupt_enable(key);
            break;
        }
        uint16_t free = (tx_read - tx_write - 1u) & (TX_SIZE - 1u);
        if (free < (c == '\n' ? 2u : 1u))
        {
            tx_dropped = true;
            rt_hw_interrupt_enable(key);
            break;
        }
        if (c == '\n')
        {
            st_cdc_tx_queue[tx_write] = '\r';
            tx_write = (tx_write + 1u) & (TX_SIZE - 1u);
        }
        st_cdc_tx_queue[tx_write] = c;
        tx_write = (tx_write + 1u) & (TX_SIZE - 1u);
        rt_hw_interrupt_enable(key);
    }
    return true;
}

static void _cdc_service(void)
{
    static const char truncated[] = "\r\n[USB output truncated]\r\n";
    rt_base_t key = rt_hw_interrupt_disable();
    if (configured && st_cdc_device.dev_state == USBD_STATE_CONFIGURED)
    {
        _cdc_arm_out_if_room();
        USBD_CDC_HandleTypeDef *cls = st_cdc_device.pClassData;
        if (cls && cls->TxState == 0 && !st_cdc_pcd.IN_ep[CDC_IN_EP & 0x7f].is_stall)
        {
            uint16_t next = tx_read;
            uint16_t length = 0;
            bool report_drop = false;
            while (next != tx_write && length < TX_PACKET_SIZE)
            {
                st_cdc_tx_packet[length++] = st_cdc_tx_queue[next];
                next = (next + 1u) & (TX_SIZE - 1u);
            }
            if (!length && tx_dropped)
            {
                length = sizeof(truncated) - 1u;
                memcpy(st_cdc_tx_packet, truncated, length);
                report_drop = true;
            }
            if (length && USBD_CDC_SetTxBuffer(&st_cdc_device, st_cdc_tx_packet, length) == USBD_OK &&
                USBD_CDC_TransmitPacket(&st_cdc_device) == USBD_OK)
            {
                tx_read = next;
                if (report_drop)
                    tx_dropped = false;
            }
        }
    }
    rt_hw_interrupt_enable(key);
}

/* STM32F103 has a fixed external D+ pull-up on this board. Never drive D+
 * high. Pull it low as slow open drain only during soft _cdc_detach, then float it. */
static void _cdc_detach(void)
{
    __HAL_RCC_GPIOA_CLK_ENABLE();
    GPIOA->BRR = GPIO_PIN_12;
    MODIFY_REG(GPIOA->CRH, GPIO_CRH_MODE12 | GPIO_CRH_CNF12, GPIO_CRH_CNF12_0 | GPIO_CRH_MODE12_1);
    MODIFY_REG(GPIOA->CRH, GPIO_CRH_MODE11 | GPIO_CRH_CNF11, GPIO_CRH_CNF11_0);
}

static void _cdc_attach(void)
{
    MODIFY_REG(GPIOA->CRH, GPIO_CRH_MODE12 | GPIO_CRH_CNF12, GPIO_CRH_CNF12_0);
}

static void _cdc_worker(void *context)
{
    (void)context;
    _cdc_detach();
    rt_thread_mdelay(USB_DETACH_MS);
    if (HAL_RCCEx_GetPeriphCLKFreq(RCC_PERIPHCLK_USB) != 48000000u)
    {
        rt_kprintf("USB CDC disabled: USB clock is not 48 MHz\n");
        return;
    }
    st_cdc_class = USBD_CDC;
    st_cdc_class.GetFSConfigDescriptor = st_cdc_get_config;
    /* ST's USBD_Init discards the LL_Init status; check its postcondition. */
    if (USBD_Init(&st_cdc_device, &st_cdc_descriptors, 0) != USBD_OK ||
        st_cdc_pcd.State != HAL_PCD_STATE_READY ||
        USBD_RegisterClass(&st_cdc_device, &st_cdc_class) != USBD_OK ||
        USBD_CDC_RegisterInterface(&st_cdc_device, &st_cdc_iface) != USBD_OK ||
        USBD_LL_Start(&st_cdc_device) != USBD_OK)
    {
        rt_kprintf("USB CDC failed to start; USART1 console retained\n");
        return;
    }
    _cdc_attach();
    for (;;)
    {
        _cdc_service();
        rt_thread_mdelay(1);
    }
}

static int bluepill_st_cdc_start(void)
{
    rt_err_t rc = rt_thread_init(&st_cdc_worker, "stcdc", _cdc_worker, RT_NULL,
                                 st_cdc_worker_stack, sizeof(st_cdc_worker_stack),
                                 FINSH_THREAD_PRIORITY - 1, 1);
    return rc == RT_EOK ? rt_thread_startup(&st_cdc_worker) : rc;
}
INIT_APP_EXPORT(bluepill_st_cdc_start);

void USB_HP_CAN1_TX_IRQHandler(void)
{
    rt_interrupt_enter();
    HAL_PCD_IRQHandler(&st_cdc_pcd);
    rt_interrupt_leave();
}

void USB_LP_CAN1_RX0_IRQHandler(void)
{
    rt_interrupt_enter();
    HAL_PCD_IRQHandler(&st_cdc_pcd);
    rt_interrupt_leave();
}

void USBWakeUp_IRQHandler(void)
{
    /* No EXTI wake/STOP mode in this BSP; normal resume uses USB LP. */
    HAL_PCD_WKUP_IRQHandler(&st_cdc_pcd);
}

void HAL_PCD_SetupStageCallback(PCD_HandleTypeDef *pcd)
{
    USBD_HandleTypeDef *dev = pcd->pData;
    uint8_t *setup = (uint8_t *)pcd->Setup;
    if (st_cdc_setup_allowed(setup, dev->dev_state == USBD_STATE_CONFIGURED && dev->pClassData != NULL))
        USBD_LL_SetupStage(dev, setup);
    else
    {
        dev->ep0_state = USBD_EP0_STALL;
        USBD_CtlError(dev, &dev->request);
    }
}

void HAL_PCD_DataOutStageCallback(PCD_HandleTypeDef *pcd, uint8_t ep)
{
    USBD_LL_DataOutStage(pcd->pData, ep, pcd->OUT_ep[ep].xfer_buff);
}

void HAL_PCD_DataInStageCallback(PCD_HandleTypeDef *pcd, uint8_t ep)
{
    USBD_LL_DataInStage(pcd->pData, ep, pcd->IN_ep[ep].xfer_buff);
}

void HAL_PCD_ResetCallback(PCD_HandleTypeDef *pcd)
{
    USBD_LL_SetSpeed(pcd->pData, USBD_SPEED_FULL);
    USBD_LL_Reset(pcd->pData);
}

void HAL_PCD_SuspendCallback(PCD_HandleTypeDef *pcd)
{
    USBD_HandleTypeDef *dev = pcd->pData;
    if (dev->dev_state != USBD_STATE_SUSPENDED)
        USBD_LL_Suspend(dev);
}

void HAL_PCD_ResumeCallback(PCD_HandleTypeDef *pcd)
{
    USBD_LL_Resume(pcd->pData);
}

static USBD_StatusTypeDef _cdc_hal_status(HAL_StatusTypeDef hal)
{
    return hal == HAL_OK ? USBD_OK : hal == HAL_BUSY ? USBD_BUSY : USBD_FAIL;
}

USBD_StatusTypeDef USBD_LL_Init(USBD_HandleTypeDef *dev)
{
    st_cdc_pcd.Instance = USB;
    st_cdc_pcd.Init.dev_endpoints = 8;
    st_cdc_pcd.Init.speed = PCD_SPEED_FULL;
    st_cdc_pcd.Init.phy_itface = PCD_PHY_EMBEDDED;
    st_cdc_pcd.Init.low_power_enable = 0;
    st_cdc_pcd.pData = dev;
    dev->pData = &st_cdc_pcd;
    if (HAL_PCD_Init(&st_cdc_pcd) != HAL_OK)
        return USBD_FAIL;
    for (unsigned i = 0; i < sizeof(st_cdc_pma) / sizeof(st_cdc_pma[0]); ++i)
    {
        if (HAL_PCDEx_PMAConfig(&st_cdc_pcd, st_cdc_pma[i].ep, PCD_SNG_BUF, st_cdc_pma[i].offset) != HAL_OK)
        {
            (void)HAL_PCD_DeInit(&st_cdc_pcd);
            return USBD_FAIL;
        }
    }
    return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_DeInit(USBD_HandleTypeDef *dev)
{
    return _cdc_hal_status(HAL_PCD_DeInit(dev->pData));
}

USBD_StatusTypeDef USBD_LL_Start(USBD_HandleTypeDef *dev)
{
    HAL_StatusTypeDef rc = HAL_PCD_Start(dev->pData);
    if (rc == HAL_OK)
    {
        HAL_NVIC_ClearPendingIRQ(USB_LP_CAN1_RX0_IRQn);
        HAL_NVIC_ClearPendingIRQ(USB_HP_CAN1_TX_IRQn);
        HAL_NVIC_SetPriority(USB_LP_CAN1_RX0_IRQn, USB_IRQ_PRIORITY, 0);
        HAL_NVIC_SetPriority(USB_HP_CAN1_TX_IRQn, USB_IRQ_PRIORITY, 0);
        HAL_NVIC_EnableIRQ(USB_LP_CAN1_RX0_IRQn);
        HAL_NVIC_EnableIRQ(USB_HP_CAN1_TX_IRQn);
    }
    return _cdc_hal_status(rc);
}

USBD_StatusTypeDef USBD_LL_Stop(USBD_HandleTypeDef *dev)
{
    _cdc_detach();
    HAL_NVIC_DisableIRQ(USB_LP_CAN1_RX0_IRQn);
    HAL_NVIC_DisableIRQ(USB_HP_CAN1_TX_IRQn);
    return _cdc_hal_status(HAL_PCD_Stop(dev->pData));
}

USBD_StatusTypeDef USBD_LL_OpenEP(USBD_HandleTypeDef *dev, uint8_t address, uint8_t type, uint16_t packet)
{
    return _cdc_hal_status(HAL_PCD_EP_Open(dev->pData, address, packet, type));
}

USBD_StatusTypeDef USBD_LL_CloseEP(USBD_HandleTypeDef *dev, uint8_t address)
{
    return _cdc_hal_status(HAL_PCD_EP_Close(dev->pData, address));
}

USBD_StatusTypeDef USBD_LL_FlushEP(USBD_HandleTypeDef *dev, uint8_t address)
{
    return _cdc_hal_status(HAL_PCD_EP_Flush(dev->pData, address));
}

/* Drop just the in-flight packet on host-requested halt, never wedge the
 * class TxState. Report the interruption through the normal truncation path. */
static void _cdc_cancel_in(USBD_HandleTypeDef *dev, PCD_HandleTypeDef *pcd)
{
    const uint8_t ep = CDC_IN_EP & 0x7fu;
    USBD_CDC_HandleTypeDef *cls = dev->pClassData;
    PCD_CLEAR_TX_EP_CTR(pcd->Instance, ep);
    if (cls && cls->TxState)
    {
        tx_dropped |= dev->ep_in[ep].total_length != 0;
        dev->ep_in[ep].total_length = 0;
        cls->TxState = 0;
    }
}

USBD_StatusTypeDef USBD_LL_StallEP(USBD_HandleTypeDef *dev, uint8_t address)
{
    PCD_HandleTypeDef *pcd = dev->pData;
    HAL_StatusTypeDef rc = HAL_PCD_EP_SetStall(pcd, address);
    if (rc == HAL_OK && address == CDC_IN_EP)
        _cdc_cancel_in(dev, pcd);
    return _cdc_hal_status(rc);
}

USBD_StatusTypeDef USBD_LL_ClearStallEP(USBD_HandleTypeDef *dev, uint8_t address)
{
    PCD_HandleTypeDef *pcd = dev->pData;
    if (address == CDC_OUT_EP)
    {
        /* HAL's clear-stall makes OUT VALID before providing a fresh buffer.
         * Keep it NAKed; a pending CTR still owns its original PMA result. */
        PCD_SET_EP_RX_STATUS(pcd->Instance, CDC_OUT_EP, USB_EP_RX_NAK);
        PCD_CLEAR_RX_DTOG(pcd->Instance, CDC_OUT_EP);
        pcd->OUT_ep[CDC_OUT_EP].is_stall = 0;
        if (!(PCD_GET_ENDPOINT(pcd->Instance, CDC_OUT_EP) & USB_EP_CTR_RX))
        {
            rx_armed = false;
            _cdc_arm_out_if_room();
        }
        return USBD_OK;
    }
    HAL_StatusTypeDef rc = HAL_PCD_EP_ClrStall(pcd, address);
    if (rc == HAL_OK && address == CDC_IN_EP)
        _cdc_cancel_in(dev, pcd);
    return _cdc_hal_status(rc);
}

uint8_t USBD_LL_IsStallEP(USBD_HandleTypeDef *dev, uint8_t address)
{
    PCD_HandleTypeDef *pcd = dev->pData;
    return address & 0x80 ? pcd->IN_ep[address & 0x7f].is_stall : pcd->OUT_ep[address & 0x7f].is_stall;
}

USBD_StatusTypeDef USBD_LL_SetUSBAddress(USBD_HandleTypeDef *dev, uint8_t address)
{
    return _cdc_hal_status(HAL_PCD_SetAddress(dev->pData, address));
}

USBD_StatusTypeDef USBD_LL_Transmit(USBD_HandleTypeDef *dev, uint8_t address, uint8_t *buf, uint16_t len)
{
    /* STM32F1 HAL writes halfwords and reads one extra byte for odd lengths.
     * Stage only a final, odd EP0 packet: the legacy core uses the PCD's
     * advancing source pointer to continue multi-packet control transfers. */
    if ((address & 0x7fu) == 0 && len < USB_MAX_EP0_SIZE && (len & 1u))
    {
        memcpy(st_cdc_ep0_tail, buf, len);
        st_cdc_ep0_tail[len] = 0;
        buf = st_cdc_ep0_tail;
    }
    return _cdc_hal_status(HAL_PCD_EP_Transmit(dev->pData, address, buf, len));
}

USBD_StatusTypeDef USBD_LL_PrepareReceive(USBD_HandleTypeDef *dev, uint8_t address, uint8_t *buf, uint16_t len)
{
    return _cdc_hal_status(HAL_PCD_EP_Receive(dev->pData, address, buf, len));
}

uint32_t USBD_LL_GetRxDataSize(USBD_HandleTypeDef *dev, uint8_t address)
{
    return HAL_PCD_EP_GetRxCount(dev->pData, address);
}

void USBD_LL_Delay(uint32_t ms)
{
    HAL_Delay(ms);
}
