#include <finsh.h>
#include <rtthread.h>
#ifdef BSP_NANO_ST_USB_CDC
#include "st_cdc_console.h"
#endif
#include "drivers/sc8.h"
#include "environment/env_classify.h"
#include "environment/env_service.h"

#define AIR_WATCH_INTERVAL_MS 5000
#define CTRL_C 3
#define AIR_PARTIAL_READING 1  /* Preserve the report without FinSH's negative-status footer. */

/* The Nano board console polls the active USB CDC or USART1 input. */
extern signed char rt_hw_console_getchar(void);

static void format_centi(char text[12], int value)
{
    unsigned int magnitude = value < 0 ? 0U - (unsigned int)value : (unsigned int)value;
    rt_snprintf(text, 12, "%s%u.%02u", value < 0 ? "-" : "", magnitude / 100U, magnitude % 100U);
}

static void print_co2(const struct env_sample *sample, int rated)
{
    const char *warning = "";
    if (sample->sc8_error)
    {
        if (rated)
            rt_kprintf("CO2: unavailable (sc8: %s)\n", sample->sc8_error);
        else
            rt_kprintf("sc8: %s\n", sample->sc8_error);
        return;
    }
    if (sample->co2_ppm < SC8_MIN_PPM || sample->co2_ppm > SC8_MAX_PPM)
        warning = " (outside 400-5000 ppm spec)";
    if (rated)
        rt_kprintf("CO2: %u ppm, %s%s\n", sample->co2_ppm, env_classify(ENV_CO2, (int)sample->co2_ppm), warning);
    else
        rt_kprintf("CO2: %u ppm%s\n", sample->co2_ppm, warning);
}

static void print_sample(const struct env_sample *sample, int rated)
{
    char temp[12], rh[12];
    if (!rated)
        rt_kprintf("\naht20:\n");
    if (sample->aht20_error)
    {
        if (rated)
            rt_kprintf("Temperature: unavailable (aht20: %s)\nHumidity: unavailable\n", sample->aht20_error);
        else
            rt_kprintf("aht20: %s\n", sample->aht20_error);
    }
    else
    {
        format_centi(temp, sample->climate.temp_centi);
        format_centi(rh, (int)sample->climate.rh_centi);
        if (rated)
        {
            rt_kprintf("Temperature: %s C, %s\n", temp, env_classify(ENV_TEMPERATURE, sample->climate.temp_centi));
            rt_kprintf("Humidity: %s %%RH, %s\n", rh, env_classify(ENV_HUMIDITY, (int)sample->climate.rh_centi));
        }
        else
            rt_kprintf("Temperature: %s C, Humidity: %s %%RH\n", temp, rh);
    }
    if (!rated)
        rt_kprintf("\nsc8:\n");
    print_co2(sample, rated);
}

static void print_bands(enum env_metric metric, const char *heading)
{
    size_t i, count;
    char range[24];
    const struct env_band *bands = env_bands(metric, &count);

    rt_kprintf("%s:\n", heading);
    for (i = 0; i < count; i++)
    {
        if (i == 0)
            rt_snprintf(range, sizeof(range), "< %d", bands[i + 1].min);
        else if (i + 1 == count)
            rt_snprintf(range, sizeof(range), ">= %d", bands[i].min);
        else
            rt_snprintf(range, sizeof(range), "%d - %d", bands[i].min, bands[i + 1].min);
        rt_kprintf("    %-14s%s\n", range, bands[i].label);
    }
}

static void print_classification(void)
{
    print_bands(ENV_TEMPERATURE, "Temperature (C)");
    rt_kprintf("\n");
    print_bands(ENV_HUMIDITY, "Humidity (%RH)");
    rt_kprintf("\n");
    print_bands(ENV_CO2, "CO2 (ppm)");
    rt_kprintf("\nRanges include the lower bound and exclude the upper bound.\n");
}

static void print_help(void)
{
    rt_kprintf("Usage: air [--sensor | --classify | --watch | --help]\n");
    rt_kprintf("  air             Read and rate temperature, humidity and CO2 once\n");
    rt_kprintf("  air --sensor    Read each sensor once without ratings\n");
    rt_kprintf("  air --classify  Show rating thresholds without reading sensors\n");
    rt_kprintf("  air --watch     Sample every 5 seconds (elapsed); Ctrl+C to stop\n");
    rt_kprintf("  air --help      Show this help\n");
}

static void watch(void)
{
    rt_tick_t last = rt_tick_get();
    rt_uint64_t elapsed = 0;
    const rt_tick_t interval = rt_tick_from_millisecond(AIR_WATCH_INTERVAL_MS);

    for (;;)
    {
        unsigned int seconds;
        struct env_sample sample;
        rt_tick_t started = rt_tick_get();
        elapsed += (rt_tick_t)(started - last);
        last = started;
        seconds = (unsigned int)(elapsed / RT_TICK_PER_SECOND);
        sample = env_sample_once();
        rt_kprintf("===========elapsed %02u:%02u:%02u===========\n", seconds / 3600U, (seconds / 60U) % 60U, seconds % 60U);
        print_sample(&sample, 1);
        /* Each read is bounded. Poll between samples, without a second shell reader. */
        do
        {
#ifdef BSP_NANO_ST_USB_CDC
            /* FinSH owns the RX reset; let it resume after a transport change. */
            if (bluepill_st_cdc_handoff_pending())
                return;
#endif
            if (rt_hw_console_getchar() == CTRL_C)
            {
                rt_kprintf("air: watch stopped\n");
                return;
            }
        } while ((rt_tick_t)(rt_tick_get() - started) < interval);
    }
}

static int air(int argc, char **argv)
{
    if (argc == 1 || (argc == 2 && rt_strcmp(argv[1], "--sensor") == 0))
    {
        const struct env_sample sample = env_sample_once();
        print_sample(&sample, argc == 1);
        return sample.aht20_error || sample.sc8_error ? AIR_PARTIAL_READING : RT_EOK;
    }
    if (argc == 2 && rt_strcmp(argv[1], "--classify") == 0)
        print_classification();
    else if (argc == 2 && rt_strcmp(argv[1], "--watch") == 0)
        watch();
    else if (argc == 2 && rt_strcmp(argv[1], "--help") == 0)
        print_help();
    else
    {
        print_help();
        return -RT_EINVAL;
    }
    return RT_EOK;
}
MSH_CMD_EXPORT(air, Read and rate ambient air or watch continuously);
