/*
 * Copyright (c) 2026, Blue Pill CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent STM32Cube legacy CDC console
 */
#ifndef __BLUEPILL_ST_USBD_CONF_H__
#define __BLUEPILL_ST_USBD_CONF_H__

#include <stm32f1xx_hal.h>
#include <string.h>

#define USBD_MAX_NUM_INTERFACES 1U /* this legacy core treats it as max index */
#define USBD_MAX_NUM_CONFIGURATION 1U
#define USBD_MAX_STR_DESC_SIZ 96U
#define USBD_SUPPORT_USER_STRING_DESC 0U
#define USBD_SELF_POWERED 0U
#define USBD_DEBUG_LEVEL 0U
#define USBD_malloc st_cdc_alloc
#define USBD_free st_cdc_free
#define USBD_memset memset
#define USBD_memcpy memcpy
#define USBD_UsrLog(...) ((void)0)
#define USBD_ErrLog(...) ((void)0)
#define USBD_DbgLog(...) ((void)0)

void *st_cdc_alloc(uint32_t size);
void st_cdc_free(void *ptr);

#endif
