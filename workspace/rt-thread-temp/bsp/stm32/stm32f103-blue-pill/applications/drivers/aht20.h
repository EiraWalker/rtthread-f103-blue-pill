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

struct aht20_reading
{
    int temp_centi;            /* Hundredths of a degree Celsius. */
    unsigned int rh_centi;     /* Hundredths of a percent RH. */
};

/* Thread context, exclusive PB6/PB7 use. Returns NULL on success, static error otherwise. */
const char *aht20_read(struct aht20_reading *reading);

#endif
