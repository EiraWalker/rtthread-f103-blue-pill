#include "env_classify.h"

static const struct env_band temperature[] =
{
    {0, ENV_COLD}, {16, ENV_SLIGHTLY_COOL}, {20, ENV_COMFORTABLE},
    {24, ENV_SLIGHTLY_WARM}, {26, ENV_WARM}, {28, ENV_HOT},
};
static const struct env_band humidity[] =
{
    {0, ENV_EXTREMELY_DRY}, {20, ENV_VERY_DRY}, {30, ENV_SLIGHTLY_DRY},
    {40, ENV_COMFORTABLE}, {60, ENV_SLIGHTLY_HUMID}, {70, ENV_HUMID},
};
static const struct env_band co2[] =
{
    {0, ENV_EXCELLENT}, {600, ENV_GOOD}, {800, ENV_ACCEPTABLE},
    {1000, ENV_POOR}, {1500, ENV_VERY_POOR}, {2000, ENV_BAD}, {3000, ENV_SEVERE},
};

static const char *const rating_labels[ENV_RATING_COUNT] =
{
    [ENV_UNAVAILABLE] = "Unavailable",
    [ENV_COLD] = "Cold",
    [ENV_SLIGHTLY_COOL] = "Slightly cool",
    [ENV_COMFORTABLE] = "Comfortable",
    [ENV_SLIGHTLY_WARM] = "Slightly warm",
    [ENV_WARM] = "Warm",
    [ENV_HOT] = "Hot",
    [ENV_EXTREMELY_DRY] = "Extremely dry",
    [ENV_VERY_DRY] = "Very dry",
    [ENV_SLIGHTLY_DRY] = "Slightly dry",
    [ENV_SLIGHTLY_HUMID] = "Slightly humid",
    [ENV_HUMID] = "Humid",
    [ENV_EXCELLENT] = "Excellent",
    [ENV_GOOD] = "Good",
    [ENV_ACCEPTABLE] = "Acceptable",
    [ENV_POOR] = "Poor",
    [ENV_VERY_POOR] = "Very poor",
    [ENV_BAD] = "Bad",
    [ENV_SEVERE] = "Severe",
};

const char *env_rating_label(enum env_rating rating)
{
    return (unsigned int)rating < ENV_RATING_COUNT ? rating_labels[rating] : rating_labels[ENV_UNAVAILABLE];
}

const struct env_band *env_bands(enum env_metric metric, size_t *count)
{
    switch (metric)
    {
    case ENV_TEMPERATURE: *count = sizeof(temperature) / sizeof(*temperature); return temperature;
    case ENV_HUMIDITY: *count = sizeof(humidity) / sizeof(*humidity); return humidity;
    case ENV_CO2: *count = sizeof(co2) / sizeof(*co2); return co2;
    }
    *count = 0;
    return NULL;
}

enum env_rating env_classify(enum env_metric metric, int reading)
{
    size_t count;
    const struct env_band *bands = env_bands(metric, &count);
    int scale = metric == ENV_CO2 ? 1 : 100;
    if (count == 0)
        return ENV_UNAVAILABLE;
    while (--count != 0 && reading < bands[count].min * scale)
        ;
    return bands[count].rating;
}
