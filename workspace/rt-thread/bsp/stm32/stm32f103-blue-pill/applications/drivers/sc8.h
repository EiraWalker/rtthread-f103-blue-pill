/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-01     Hermes Agent Add the air command.
 */
#ifndef __BLUE_PILL_SC8_H__
#define __BLUE_PILL_SC8_H__

#define SC8_DEVICE_NAME "sc8"
#define SC8_MIN_PPM 400U
#define SC8_MAX_PPM 5000U

struct sc8_reading
{
    unsigned int ppm; /* Raw CO2 ppm; a valid frame can report outside the specified range. */
};

enum sc8_read_error
{
    SC8_ERR_UART_UNAVAILABLE = 0x100,
    SC8_ERR_UART_BUSY,
    SC8_ERR_UART_CONFIG,
    SC8_ERR_UART_OPEN,
    SC8_ERR_UART_CLOSE,
    SC8_ERR_TX_TIMEOUT,
    SC8_ERR_RX_BUSY,
    SC8_ERR_RECEIVE,
    SC8_ERR_CRC,
};

/* Open read-only. In thread context, read at pos 0 with size sizeof(struct
 * sc8_reading). Returns that many bytes for one fresh query reply;
 * returns a negative RT-Thread or sc8_read_error code without writing on failure.
 * The first query stops unsolicited UART output until sensor power cycle. */

#endif
