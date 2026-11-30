/*
 * Copyright (c) 2026, Blue Pill CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent STM32Cube legacy CDC console
 */
#include "usbd_cdc.h"

/* pid.codes shared private-lab ID; not a unique identity or a product ID. */
static uint8_t st_cdc_device_desc[] __attribute__((aligned(4))) = {
    /* Class/subclass 02/02 lets Windows match the inbox USB serial driver. */
    18, USB_DESC_TYPE_DEVICE, 0x00, 0x02, 0x02, 0x02, 0, USB_MAX_EP0_SIZE,
    0x09, 0x12, 0x04, 0x00, 0x00, 0x01, 1, 2, 0, 1,
};

/* Plain single-function CDC ACM, bus-powered, 100 mA, no remote wake. */
static uint8_t st_cdc_config_desc[] __attribute__((aligned(4))) = {
    9, USB_DESC_TYPE_CONFIGURATION, USB_CDC_CONFIG_DESC_SIZ, 0, 2, 1, 0, 0x80, 50,
    9, USB_DESC_TYPE_INTERFACE, 0, 0, 1, 0x02, 0x02, 0x01, 0,
    5, 0x24, 0x00, 0x10, 0x01, /* CDC 1.10 */
    5, 0x24, 0x01, 0, 1,       /* call management */
    4, 0x24, 0x02, 0x02,       /* line coding and control line state */
    5, 0x24, 0x06, 0, 1,       /* union of communication and data interfaces */
    7, USB_DESC_TYPE_ENDPOINT, CDC_CMD_EP, 0x03, CDC_CMD_PACKET_SIZE, 0, CDC_FS_BINTERVAL,
    9, USB_DESC_TYPE_INTERFACE, 1, 0, 2, 0x0a, 0, 0, 0,
    7, USB_DESC_TYPE_ENDPOINT, CDC_OUT_EP, 0x02, CDC_DATA_FS_OUT_PACKET_SIZE, 0, 0,
    7, USB_DESC_TYPE_ENDPOINT, CDC_IN_EP, 0x02, CDC_DATA_FS_IN_PACKET_SIZE, 0, 0,
};
_Static_assert(sizeof(st_cdc_device_desc) == 18, "invalid CDC device descriptor");
_Static_assert(sizeof(st_cdc_config_desc) == USB_CDC_CONFIG_DESC_SIZ, "invalid CDC config descriptor");

static uint8_t st_cdc_str[USBD_MAX_STR_DESC_SIZ] __attribute__((aligned(4)));
static uint8_t lang[] __attribute__((aligned(4))) = {4, USB_DESC_TYPE_STRING, 0x09, 0x04};

static uint8_t *_cdc_desc_device(USBD_SpeedTypeDef speed, uint16_t *length)
{
    (void)speed;
    *length = sizeof(st_cdc_device_desc);
    return st_cdc_device_desc;
}

static uint8_t *_cdc_desc_language(USBD_SpeedTypeDef speed, uint16_t *length)
{
    (void)speed;
    *length = sizeof(lang);
    return lang;
}

static uint8_t *_cdc_desc_manufacturer(USBD_SpeedTypeDef speed, uint16_t *length)
{
    (void)speed;
    USBD_GetString((uint8_t *)"Local Lab", st_cdc_str, length);
    return st_cdc_str;
}

static uint8_t *_cdc_desc_product(USBD_SpeedTypeDef speed, uint16_t *length)
{
    (void)speed;
    USBD_GetString((uint8_t *)"RT-Thread Nano Blue Pill ST CDC", st_cdc_str, length);
    return st_cdc_str;
}

uint8_t *st_cdc_get_config(uint16_t *length)
{
    *length = sizeof(st_cdc_config_desc);
    return st_cdc_config_desc;
}

USBD_DescriptorsTypeDef st_cdc_descriptors = {
    _cdc_desc_device, _cdc_desc_language, _cdc_desc_manufacturer, _cdc_desc_product, NULL, NULL, NULL,
};
