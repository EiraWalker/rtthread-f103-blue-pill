#include "env_classify.h"

static const struct env_band temperature[] = {
    {0, "Cold"}, {16, "Slightly cool"}, {20, "Comfortable"},
    {24, "Slightly warm"}, {26, "Warm"}, {28, "Hot"},
};
static const struct env_band humidity[] = {
    {0, "Extremely dry"}, {20, "Very dry"}, {30, "Slightly dry"},
    {40, "Comfortable"}, {60, "Slightly humid"}, {70, "Humid"},
};
static const struct env_band co2[] = {
    {0, "Excellent"}, {600, "Good"}, {800, "Acceptable"},
    {1000, "Poor"}, {1500, "Very poor"}, {2000, "Bad"}, {3000, "Severe"},
};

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

const char *env_classify(enum env_metric metric, int reading)
{
    size_t count;
    const struct env_band *bands = env_bands(metric, &count);
    int scale = metric == ENV_CO2 ? 1 : 100;
    if (count == 0)
        return NULL;
    while (--count != 0 && reading < bands[count].min * scale)
        ;
    return bands[count].label;
}
