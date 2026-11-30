from pathlib import Path
import re

worktree = Path(__file__).resolve().parent.parent / 'rt-thread-st-cdc'
bsp = worktree / 'bsp/stm32/stm32f103-blue-pill'
usb = bsp / 'st_usb_cdc'

def edit(path, fn):
    raw = path.read_bytes()
    nl = b'\r\n' if b'\r\n' in raw else b'\n'
    src = raw.replace(b'\r\n', b'\n').decode()
    out = fn(src)
    assert out != src, path
    path.write_bytes(out.encode().replace(b'\n', nl))

def replace(src, old, new):
    assert src.count(old) == 1, old
    return src.replace(old, new)

notice = '''/*
 * Copyright (c) 2026, Blue Pill CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent STM32Cube legacy CDC console
 */'''
for name in ('st_cdc_console.c', 'st_cdc_descriptors.c', 'st_cdc_console.h', 'usbd_conf.h'):
    def fix(c):
        c = replace(c, '/* SPDX-License-Identifier: Apache-2.0 */', notice)
        if name.endswith('.h'):
            c = re.sub(r'(?m)^(#(?:ifndef|define) )(BLUEPILL_ST_\w+_H)$', r'\g<1>__\2__', c)
        return c
    edit(usb / name, fix)

edit(usb / 'st_cdc_console.h', lambda c: replace(c, '''/* -2: UART fallback; -1: USB owns input but no byte is available. */
int bluepill_st_cdc_console_poll(void);
bool bluepill_st_cdc_takeover(void);''', '''enum
{
    ST_CDC_INPUT_UART = -2,
    ST_CDC_INPUT_NO_DATA = -1,
};

int bluepill_st_cdc_console_poll(void);
int rt_hw_console_take_rx_reset(void);
void bluepill_st_uart_discard_rx(void);'''))

def console_edits(c):
    for old, new in {'arm_out_if_room':'_cdc_arm_out_if_room', 'status':'_cdc_hal_status', 'worker':'_cdc_worker', 'attach':'_cdc_attach', 'detach':'_cdc_detach', 'service_cdc':'_cdc_service', 'cdc_init':'_cdc_init', 'cdc_deinit':'_cdc_deinit', 'cdc_control':'_cdc_control', 'cdc_receive':'_cdc_receive'}.items():
        c = re.sub(r'\b' + old + r'\b(?=\(|,)', new, c)
    c = replace(c, ', "stcdc", worker,', ', "stcdc", _cdc_worker,') if ', "stcdc", worker,' in c else c
    c = replace(c, 'uint16_t free = (rx_read - rx_write - 1u) & (RX_SIZE - 1u);\n    if (!rx_armed && free >= RX_PACKET_SIZE &&', 'uint16_t free = (rx_read - rx_write - 1u) & (RX_SIZE - 1u);\n    if (!rx_armed && free >= RX_PACKET_SIZE &&\n        !st_cdc_pcd.OUT_ep[CDC_OUT_EP].is_stall &&')
    c = replace(c, '    int result = -1;', '    int result = ST_CDC_INPUT_NO_DATA;')
    c = replace(c, '            result = -2;', '            result = ST_CDC_INPUT_UART;')
    c = replace(c, 'extern void bluepill_st_uart_discard_rx(void);\n\nbool bluepill_st_cdc_takeover(void)', 'int rt_hw_console_take_rx_reset(void)')
    c = replace(c, 'if (cls && cls->TxState == 0)', 'if (cls && cls->TxState == 0 && !st_cdc_pcd.IN_ep[CDC_IN_EP & 0x7f].is_stall)')
    c = replace(c, '''    case USB_REQ_RECIPIENT_DEVICE:
        /* Only string indices 0..2 are implemented in this BSP. */
        return !(request == USB_REQ_GET_DESCRIPTOR && (value >> 8) == USB_DESC_TYPE_STRING && (value & 0xffu) > 2);
    case USB_REQ_RECIPIENT_INTERFACE:
        return class_ready && index <= 1;
    case USB_REQ_RECIPIENT_ENDPOINT:
        return index == 0 || index == 0x80 || index == CDC_IN_EP || index == CDC_OUT_EP || index == CDC_CMD_EP;''', '''    case USB_REQ_RECIPIENT_DEVICE:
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
        return request == USB_REQ_GET_STATUS && type == 0x82u && value == 0 && length == 2;''')
    c = replace(c, '''USBD_StatusTypeDef USBD_LL_StallEP(USBD_HandleTypeDef *dev, uint8_t address)
{
    return _cdc_hal_status(HAL_PCD_EP_SetStall(dev->pData, address));
}

USBD_StatusTypeDef USBD_LL_ClearStallEP(USBD_HandleTypeDef *dev, uint8_t address)
{
    return _cdc_hal_status(HAL_PCD_EP_ClrStall(dev->pData, address));
}''', '''/* Drop just the in-flight packet on host-requested halt, never wedge the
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
}''')
    c = replace(c, '_cdc_control, cdc_receive}', '_cdc_control, _cdc_receive}')
    return c
edit(usb / 'st_cdc_console.c', console_edits)

def descriptor_edits(c):
    for old in ('device', 'language', 'manufacturer', 'product'):
        c = re.sub(r'\b' + old + r'\b(?=\(|,)', '_cdc_desc_' + old, c)
    return c
edit(usb / 'st_cdc_descriptors.c', descriptor_edits)

edit(bsp.parent / 'libraries/HAL_Drivers/nano/drv_console.c', lambda c: replace(c, 'if (usb != -2)', 'if (usb != ST_CDC_INPUT_UART)'))
edit(worktree / 'components/finsh/shell.c', lambda c: replace(replace(c, '''#ifdef BSP_NANO_ST_USB_CDC
#include <st_cdc_console.h>
#endif

''', '''#ifdef RT_USING_NANO_CONSOLE_RX_RESET
/* Optional transport-neutral notification for a Nano console input reset. */
extern int rt_hw_console_take_rx_reset(void);
#endif

'''), '''#ifdef BSP_NANO_ST_USB_CDC
        if (bluepill_st_cdc_takeover())''', '''#ifdef RT_USING_NANO_CONSOLE_RX_RESET
        if (rt_hw_console_take_rx_reset())'''))
edit(bsp / 'Kconfig', lambda c: replace(c, '''config BSP_NANO_ST_USB_CDC
    bool "STM32Cube USB CDC Nano shell console (local candidate)"
    depends on RT_USING_NANO && RT_USING_MSH && BSP_NANO_USART1_RX_IRQ
    default n''', '''config RT_USING_NANO_CONSOLE_RX_RESET
    bool

config BSP_NANO_ST_USB_CDC
    bool "STM32Cube USB CDC Nano shell console (local candidate)"
    depends on RT_USING_NANO && RT_USING_MSH && BSP_NANO_USART1_RX_IRQ
    select RT_USING_NANO_CONSOLE_RX_RESET
    default n'''))
edit(bsp / 'SConstruct', lambda c: replace(c, '''    need_update = not all(os.path.exists(p) for p in check_paths)''', '''    if GetDepend('BSP_NANO_ST_USB_CDC'):
        usb = os.path.join("packages", "stm32cube_legacy_usb")
        if not os.path.isfile(os.path.join(usb, "Class", "CDC", "Src", "usbd_cdc.c")):
            print("Missing pinned STM32Cube USB Device middleware under " + usb)
            exit(1)

    need_update = not all(os.path.exists(p) for p in check_paths)'''))
