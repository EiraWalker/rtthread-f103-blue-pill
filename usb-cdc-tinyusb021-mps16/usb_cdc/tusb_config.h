/*
 * Copyright (c) 2026, Blue Pill USB CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent Blue Pill Nano USB CDC integration
 */
#ifndef __BLUEPILL_TUSB_CONFIG_H__
#define __BLUEPILL_TUSB_CONFIG_H__

#define CFG_TUSB_MCU             OPT_MCU_STM32F1
#define CFG_TUSB_OS              OPT_OS_NONE
#define CFG_TUSB_RHPORT0_MODE    (OPT_MODE_DEVICE | OPT_MODE_FULL_SPEED)
#define CFG_TUSB_DEBUG           0

#define CFG_TUD_CDC              1
#define CFG_TUD_CDC_TX_OVERWRITABLE_IF_NOT_CONNECTED 0
#define CFG_TUD_ENDPOINT0_SIZE   64
#define CFG_TUD_TASK_QUEUE_SZ    32
#define CFG_TUD_CDC_RX_BUFSIZE   256
#define CFG_TUD_CDC_TX_BUFSIZE   256
#define CFG_TUD_CDC_EP_BUFSIZE   16

#endif
