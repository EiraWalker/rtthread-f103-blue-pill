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

#define SC8_MIN_PPM 400U
#define SC8_MAX_PPM 5000U

/* Thread context, exclusive USART2 use. Returns NULL on success, static error otherwise.
 * The first query stops the module's unsolicited UART output until sensor power cycle. */
const char *sc8_read_ppm(unsigned int *ppm);

#endif
