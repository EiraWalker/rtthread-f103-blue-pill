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

#include <stdint.h>
#include <rtthread.h>

struct env_sample
{
    struct
    {
        int temp_centi;
        unsigned int rh_centi;
    } climate;
    unsigned int co2_ppm;
    const char *aht20_error;
    const char *sc8_error;
};

struct env_snapshot
{
    struct env_sample sample;
    uint64_t elapsed_ms; /* Service uptime at sample completion. */
    uint32_t sequence;   /* Starts at one and wraps naturally. */
};

int env_service_init(void);
/* Thread context only. Returns -RT_EEMPTY until the first sample completes. */
rt_err_t env_service_get_latest(struct env_snapshot *out);

/* Single-consumer notification; multiple updates can coalesce. */
rt_err_t env_service_wait_update(void);

/* Take one fresh reading from each sensor, even if the other fails. A value is
 * valid only when that sensor's error is NULL. Drivers serialize their transactions. */
struct env_sample env_sample_once(void);

#endif
