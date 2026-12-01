/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-01     Hermes Agent Add the air command.
 */
#ifndef __BLUE_PILL_AHT20_H__
#define __BLUE_PILL_AHT20_H__

#define AHT20_DEVICE_NAME "aht20"

struct aht20_reading
{
    int temp_centi;            /* Hundredths of a degree Celsius. */
    unsigned int rh_centi;     /* Hundredths of a percent RH. */
};

enum aht20_read_error
{
    AHT20_ERR_BUS_UNAVAILABLE = 0x100,
    AHT20_ERR_NO_ACK,
    AHT20_ERR_BUS_LOW,
    AHT20_ERR_STATUS,
    AHT20_ERR_UNCALIBRATED,
    AHT20_ERR_ALREADY_BUSY,
    AHT20_ERR_TRIGGER,
    AHT20_ERR_FRAME,
    AHT20_ERR_CRC,
};

/* Open read-only. In thread context, read at pos 0 with size sizeof(struct
 * aht20_reading). Returns that many bytes for one fresh temperature/RH pair;
 * returns a negative RT-Thread or aht20_read_error code without writing on failure. */

#endif
