/*
 * Copyright (c) 2026, Blue Pill USB CDC contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-11-28     Hermes Agent Blue Pill Nano USB CDC integration
 */
#include "tusb.h"

#define USB_CONFIG_LENGTH (TUD_CONFIG_DESC_LEN + TUD_CDC_DESC_LEN)

enum
{
    USB_STRING_LANGID,
    USB_STRING_MANUFACTURER,
    USB_STRING_PRODUCT,
};

static const tusb_desc_device_t usb_device_descriptor =
{
    .bLength = sizeof(tusb_desc_device_t),
    .bDescriptorType = TUSB_DESC_DEVICE,
    .bcdUSB = 0x0200,
    .bDeviceClass = TUSB_CLASS_MISC,
    .bDeviceSubClass = MISC_SUBCLASS_COMMON,
    .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
    /* pid.codes shared private-test ID. Not unique; never ship this pair. */
    .idVendor = 0x1209,
    .idProduct = 0x0002,
    .bcdDevice = 0x0103,
    .iManufacturer = USB_STRING_MANUFACTURER,
    .iProduct = USB_STRING_PRODUCT,
    .iSerialNumber = 0,
    .bNumConfigurations = 1,
};

static const uint8_t usb_configuration_descriptor[] =
{
    TUD_CONFIG_DESCRIPTOR(1, 2, 0, USB_CONFIG_LENGTH, 0, 100),
    TUD_CDC_DESCRIPTOR(0, 0, 0x81, 8, 0x02, 0x83, CFG_TUD_CDC_EP_BUFSIZE),
};

TU_VERIFY_STATIC(sizeof(usb_configuration_descriptor) == USB_CONFIG_LENGTH, "CDC config length");

uint8_t const *tud_descriptor_device_cb(void)
{
    return (const uint8_t *)&usb_device_descriptor;
}

uint8_t const *tud_descriptor_configuration_cb(uint8_t index)
{
    return index == 0 ? usb_configuration_descriptor : NULL;
}

uint16_t const *tud_descriptor_string_cb(uint8_t index, uint16_t langid)
{
    static const uint16_t english[] = {0x0304, 0x0409};
    static const char *const names[] = {NULL, "Local Lab", "RT-Thread Nano Blue Pill CDC"};
    static uint16_t descriptor[32];

    if (index == USB_STRING_LANGID)
    {
        return english;
    }
    if (langid != 0x0409 || index >= TU_ARRAY_SIZE(names))
    {
        return NULL;
    }

    const char *str = names[index];
    uint8_t len = 0;
    while (len < TU_ARRAY_SIZE(descriptor) - 1 && str[len] != '\0')
    {
        descriptor[len + 1] = (uint8_t)str[len];
        len++;
    }
    descriptor[0] = (TUSB_DESC_STRING << 8) | (2 * len + 2);
    return descriptor;
}
