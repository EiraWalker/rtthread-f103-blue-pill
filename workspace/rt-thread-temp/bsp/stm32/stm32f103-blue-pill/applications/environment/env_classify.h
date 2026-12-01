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

enum env_rating
{
    ENV_UNAVAILABLE,
    ENV_COLD, ENV_SLIGHTLY_COOL, ENV_COMFORTABLE, ENV_SLIGHTLY_WARM, ENV_WARM, ENV_HOT,
    ENV_EXTREMELY_DRY, ENV_VERY_DRY, ENV_SLIGHTLY_DRY, ENV_SLIGHTLY_HUMID, ENV_HUMID,
    ENV_EXCELLENT, ENV_GOOD, ENV_ACCEPTABLE, ENV_POOR, ENV_VERY_POOR, ENV_BAD, ENV_SEVERE,
    ENV_RATING_COUNT,
};

struct env_band
{
    int min; /* Inclusive lower bound in the displayed unit; ignored for the first band. */
    enum env_rating rating;
};

/* Call with hundredths for temperature and humidity, and integer ppm for CO2.
 * Classifying displayed precision ensures a number and its rating agree at a boundary. */
enum env_rating env_classify(enum env_metric metric, int reading);
const char *env_rating_label(enum env_rating rating);
const struct env_band *env_bands(enum env_metric metric, size_t *count);

#endif
