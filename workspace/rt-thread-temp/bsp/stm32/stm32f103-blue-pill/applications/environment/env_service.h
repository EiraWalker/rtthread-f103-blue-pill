/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-01     Hermes Agent Add the air command.
 */
#ifndef __BLUE_PILL_ENV_SERVICE_H__
#define __BLUE_PILL_ENV_SERVICE_H__

#include "drivers/aht20.h"

struct env_sample
{
    struct aht20_reading climate;
    unsigned int co2_ppm;
    const char *aht20_error;
    const char *sc8_error;
};

/* Take one fresh reading from each sensor, even if the other fails. A value is
 * valid only when that sensor's error is NULL. Drivers serialize their transactions. */
struct env_sample env_sample_once(void);

#endif
