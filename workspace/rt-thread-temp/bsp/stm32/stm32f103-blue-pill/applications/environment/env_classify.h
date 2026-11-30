/*
 * Copyright (c) 2026, Blue Pill contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * Change Logs:
 * Date           Author       Notes
 * 2026-12-01     Hermes Agent Add the air command.
 */
#ifndef __BLUE_PILL_ENV_CLASSIFY_H__
#define __BLUE_PILL_ENV_CLASSIFY_H__

#include <stddef.h>

enum env_metric { ENV_TEMPERATURE, ENV_HUMIDITY, ENV_CO2 };

struct env_band
{
    int min; /* Inclusive lower bound in the displayed unit; ignored for the first band. */
    const char *label;
};

/* Call with hundredths for temperature and humidity, and integer ppm for CO2.
 * Classifying displayed precision ensures a number and its rating agree at a boundary. */
const char *env_classify(enum env_metric metric, int reading);
const struct env_band *env_bands(enum env_metric metric, size_t *count);

#endif
