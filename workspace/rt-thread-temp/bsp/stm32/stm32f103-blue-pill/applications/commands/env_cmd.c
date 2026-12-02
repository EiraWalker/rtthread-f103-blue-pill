#include <finsh.h>
#include <rtthread.h>
#if defined(BSP_ST_USB_CDC) || defined(BSP_NANO_ST_USB_CDC)
#include "st_cdc_console.h"
#endif
#include "drivers/sc8.h"
#include "environment/env_classify.h"
#include "environment/env_service.h"
#ifdef BSP_USING_DX32_PM1AT
#include "dx32_ble.h"
#endif

#define AIR_WATCH_INTERVAL_MS 5000
#define CTRL_C 3
#define AIR_PARTIAL_READING 1  /* Preserve the report without FinSH's negative-status footer. */
#define AIR_SGR "\x1b[%s38;5;%um"
#define AIR_RESET "\x1b[0m"

enum
{
    COLOR_CYAN = 51,
    COLOR_RULE = 240,
    COLOR_MUTED = 247,
    COLOR_LABEL = 253,
    COLOR_TITLE = 254,
    COLOR_WHITE = 255,
    STYLE_BOLD = 256,
    TABLE_CELLS = 4,
    DASHBOARD_WIDTH = 56,
    SENSOR_WIDTH = 50,
};

struct table_column
{
    int width; /* Negative for left alignment. */
    int gap;   /* Unstyled spaces following the cell. */
};

struct table_layout
{
    const char *title;
    int width;
    struct table_column columns[TABLE_CELLS];
};

struct table_cell
{
    const char *text;
    unsigned int style; /* 256-color palette index, optionally with STYLE_BOLD. */
};

static const struct table_layout dashboard =
{
    "INDOOR ENVIRONMENT", DASHBOARD_WIDTH, {{-12, 2}, {8, 2}, {-5, 2}, {25, 0}},
};

static const struct table_layout sensor_table =
{
    "SENSOR READINGS", SENSOR_WIDTH, {{-8, 2}, {-16, 2}, {6, 4}, {-4, 0}},
};

/* The palette belongs to the terminal renderer, not the rating policy. */
static const unsigned char rating_colors[ENV_RATING_COUNT] =
{
    [ENV_UNAVAILABLE] = 244,
    [ENV_COLD] = 75,
    [ENV_SLIGHTLY_COOL] = 117,
    [ENV_COMFORTABLE] = 42,
    [ENV_SLIGHTLY_WARM] = 221,
    [ENV_WARM] = 208,
    [ENV_HOT] = 196,
    [ENV_EXTREMELY_DRY] = 202,
    [ENV_VERY_DRY] = 214,
    [ENV_SLIGHTLY_DRY] = 222,
    [ENV_SLIGHTLY_HUMID] = 81,
    [ENV_HUMID] = 39,
    [ENV_EXCELLENT] = 48,
    [ENV_GOOD] = 113,
    [ENV_ACCEPTABLE] = 229,
    [ENV_POOR] = 215,
    [ENV_VERY_POOR] = 209,
    [ENV_BAD] = 203,
    [ENV_SEVERE] = 197,
};

/* Color sequences occupy bytes, not columns. Reserve the longest styled cell
 * for each column, plus the newline and terminator in rt_kprintf's buffer. */
static const char table_rule[] = "--------------------------------------------------------";
_Static_assert(SENSOR_WIDTH <= DASHBOARD_WIDTH && sizeof(table_rule) - 1 == DASHBOARD_WIDTH,
               "table rule too short");
_Static_assert(DASHBOARD_WIDTH + TABLE_CELLS * (sizeof("\x1b[1;38;5;255m" AIR_RESET) - 1) + 2
               <= RT_CONSOLEBUF_SIZE - 1, "styled table row exceeds RT-Thread console buffer");

/* The Nano board console polls the active USB CDC or USART1 input. */
extern signed char rt_hw_console_getchar(void);

static void format_centi(char text[12], int value)
{
    unsigned int magnitude = value < 0 ? 0U - (unsigned int)value : (unsigned int)value;
    rt_snprintf(text, 12, "%s%u.%02u", value < 0 ? "-" : "", magnitude / 100U, magnitude % 100U);
}

static int co2_outside_spec(unsigned int ppm)
{
    return ppm < SC8_MIN_PPM || ppm > SC8_MAX_PPM;
}

static void print_table_row(const struct table_layout *table, const struct table_cell cells[TABLE_CELLS])
{
    char line[RT_CONSOLEBUF_SIZE - 2];
    size_t used = 0;

    for (size_t i = 0; i < TABLE_CELLS; ++i)
    {
        const struct table_column *column = &table->columns[i];
        int width = column->width;
        int limit = width < 0 ? -width : width;
        int count;

        if (cells[i].text[0] == '\0')
            count = rt_snprintf(line + used, sizeof(line) - used, "%*s", limit + column->gap, "");
        else
        {
            /* The tiny formatter treats explicit width zero as zero text length. */
            if (i + 1 == TABLE_CELLS && width < 0)
                width = (int)rt_strnlen(cells[i].text, (size_t)limit);
            count = rt_snprintf(line + used, sizeof(line) - used, AIR_SGR "%*.*s" AIR_RESET "%*s",
                                cells[i].style & STYLE_BOLD ? "1;" : "", cells[i].style & 255U,
                                width, limit, cells[i].text, column->gap, "");
        }
        if (count < 0 || (size_t)count >= sizeof(line) - used)
            return; /* Do not emit a partial row or an incomplete terminal escape. */
        used += (size_t)count;
    }
    rt_kprintf("%s\n", line);
}

static void print_table_rule(const struct table_layout *table)
{
    rt_kprintf(AIR_SGR "%.*s" AIR_RESET "\n", "", (unsigned int)COLOR_RULE, table->width, table_rule);
}

static void print_table_title(const struct table_layout *table, const char *elapsed)
{
    if (elapsed)
        rt_kprintf("\n" AIR_SGR "%s" AIR_RESET "%*s" AIR_SGR "%s" AIR_RESET "\n",
                   "1;", (unsigned int)COLOR_TITLE, table->title,
                   table->width - (int)(rt_strlen(table->title) + rt_strlen(elapsed)), "",
                   "", (unsigned int)COLOR_MUTED, elapsed);
    else
        rt_kprintf("\n" AIR_SGR "%s" AIR_RESET "\n", "1;", (unsigned int)COLOR_TITLE, table->title);
}

static void print_diagnostics(const struct env_sample *sample)
{
    if (sample->aht20_error)
        rt_kprintf("aht20: %s\n", sample->aht20_error);
    if (sample->sc8_error)
        rt_kprintf("sc8: %s\n", sample->sc8_error);
    else if (co2_outside_spec(sample->co2_ppm))
        rt_kprintf("sc8: outside %u-%u ppm spec\n", SC8_MIN_PPM, SC8_MAX_PPM);
}

static void print_readings(const struct env_sample *sample, rt_bool_t by_sensor, const char *elapsed)
{
    const struct table_layout *table = by_sensor ? &sensor_table : &dashboard;
    static const struct table_cell sensor_header[TABLE_CELLS] =
    {
        {"Sensor", COLOR_CYAN}, {"Parameter", COLOR_WHITE},
        {"Value", COLOR_WHITE | STYLE_BOLD}, {"Unit", COLOR_MUTED},
    };
    char temp[12] = "N/A", rh[12] = "N/A", co2[12] = "N/A";
    const struct
    {
        const char *sensor;
        const char *parameter;
        const char *value;
        const char *unit;
        enum env_metric metric;
        int reading;
        const char *error;
    } rows[] =
    {
        {"AHT20", "Temperature", temp, "C", ENV_TEMPERATURE, sample->climate.temp_centi, sample->aht20_error},
        {"", "Humidity", rh, "%RH", ENV_HUMIDITY, (int)sample->climate.rh_centi, sample->aht20_error},
        {"SC8", "CO2", co2, "ppm", ENV_CO2, (int)sample->co2_ppm, sample->sc8_error},
    };

    if (!sample->aht20_error)
    {
        format_centi(temp, sample->climate.temp_centi);
        format_centi(rh, (int)sample->climate.rh_centi);
    }
    if (!sample->sc8_error)
        rt_snprintf(co2, sizeof(co2), "%u", sample->co2_ppm);

    print_table_title(table, elapsed);
    print_table_rule(table);
    if (by_sensor)
    {
        print_table_row(table, sensor_header);
        print_table_rule(table);
    }
    for (size_t i = 0; i < sizeof(rows) / sizeof(rows[0]); ++i)
    {
        const struct table_cell value = {rows[i].value, COLOR_WHITE | STYLE_BOLD};
        const struct table_cell unit = {rows[i].unit, COLOR_MUTED};
        if (by_sensor)
        {
            const struct table_cell cells[TABLE_CELLS] =
            {
                {rows[i].sensor, COLOR_CYAN}, {rows[i].parameter, COLOR_WHITE}, value, unit,
            };
            print_table_row(table, cells);
        }
        else
        {
            const enum env_rating rating = rows[i].error ? ENV_UNAVAILABLE : env_classify(rows[i].metric, rows[i].reading);
            const struct table_cell cells[TABLE_CELLS] =
            {
                {rows[i].parameter, COLOR_LABEL}, value, unit, {env_rating_label(rating), rating_colors[rating]},
            };
            print_table_row(table, cells);
        }
    }
    print_table_rule(table);
    print_diagnostics(sample);
}

static void print_bands(enum env_metric metric, const char *heading)
{
    size_t i, count;
    char range[24];
    const struct env_band *bands = env_bands(metric, &count);

    rt_kprintf("%s:\n", heading);
    for (i = 0; i < count; i++)
    {
        const enum env_rating rating = bands[i].rating;
        if (i == 0)
            rt_snprintf(range, sizeof(range), "< %d", bands[i + 1].min);
        else if (i + 1 == count)
            rt_snprintf(range, sizeof(range), ">= %d", bands[i].min);
        else
            rt_snprintf(range, sizeof(range), "%d - %d", bands[i].min, bands[i + 1].min);
        rt_kprintf("    %-14s" AIR_SGR "%s" AIR_RESET "\n", range,
                   "", (unsigned int)rating_colors[rating], env_rating_label(rating));
    }
}

static void print_classification(void)
{
    print_bands(ENV_TEMPERATURE, "Temperature (C)");
    rt_kprintf("\n");
    print_bands(ENV_HUMIDITY, "Humidity (%RH)");
    rt_kprintf("\n");
    print_bands(ENV_CO2, "CO2 (ppm)");
    rt_kprintf("\n    Sensor read failed: " AIR_SGR "%s" AIR_RESET "\n",
               "", (unsigned int)rating_colors[ENV_UNAVAILABLE], env_rating_label(ENV_UNAVAILABLE));
    rt_kprintf("\nRanges include the lower bound and exclude the upper bound.\n");
}

static void print_help(void)
{
    rt_kprintf("Usage: air [sensor | classify | watch | help"
#ifdef BSP_USING_DX32_PM1AT
               " | send"
#endif
               "]\n");
    rt_kprintf("  air           Show the indoor environment dashboard once\n");
    rt_kprintf("  air sensor    Show the sensor readings table without ratings\n");
    rt_kprintf("  air classify  Show rating thresholds without reading sensors\n");
    rt_kprintf("  air watch     Sample every 5 seconds (elapsed); Ctrl+C to stop\n");
    rt_kprintf("  air help      Show this help\n");
#ifdef BSP_USING_DX32_PM1AT
    rt_kprintf("  air send      Send one fresh @AIR record over uart3\n");
#endif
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
        char timestamp[24];
        rt_tick_t started = rt_tick_get();
        elapsed += (rt_tick_t)(started - last);
        last = started;
        seconds = (unsigned int)(elapsed / RT_TICK_PER_SECOND);
        sample = env_sample_once();
        rt_snprintf(timestamp, sizeof(timestamp), "elapsed %02u:%02u:%02u",
                    seconds / 3600U, (seconds / 60U) % 60U, seconds % 60U);
        print_readings(&sample, RT_FALSE, timestamp);
        /* Each read is bounded. Poll between samples, without a second shell reader. */
        do
        {
#if defined(BSP_USING_DX32_PM1AT)
            if (bluepill_dx32_poll_handoff())
                return;
#elif defined(BSP_ST_USB_CDC) || defined(BSP_NANO_ST_USB_CDC)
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
#ifdef BSP_USING_DX32_PM1AT
        /* The last getchar may have set a handoff exactly at the deadline. */
        if (bluepill_dx32_poll_handoff())
            return;
#endif
    }
}

#ifdef BSP_USING_DX32_PM1AT
static int send_sample(void)
{
    char temp[12] = "null", rh[11] = "null", co2[11] = "null";
    char record[96]; /* three maximum-width 32-bit numbers and JSON syntax */
    struct env_sample sample;
    int size;

    if (!bluepill_dx32_ready())
    {
        rt_kprintf("air: uart3 unavailable\n");
        return -RT_ENOSYS;
    }
    sample = env_sample_once();
    if (sample.aht20_error == RT_NULL)
    {
        rt_snprintf(temp, sizeof(temp), "%d", sample.climate.temp_centi);
        rt_snprintf(rh, sizeof(rh), "%u", sample.climate.rh_centi);
    }
    if (sample.sc8_error == RT_NULL)
        rt_snprintf(co2, sizeof(co2), "%u", sample.co2_ppm);
    size = rt_snprintf(record, sizeof(record),
                       "@AIR {\"v\":1,\"temp_centi\":%s,\"rh_centi\":%s,\"co2_ppm\":%s}\n",
                       temp, rh, co2);
    if (size <= 0 || size >= (int)sizeof(record))
        return -RT_EINVAL;
    if (!bluepill_dx32_msh_can_publish())
        return -RT_EPERM;
    if (bluepill_dx32_write_record(record, size) != RT_EOK)
    {
        rt_kprintf("air: uart3 write failed\n");
        return -RT_EIO;
    }
    rt_kprintf("air: uart3 write complete (no BLE delivery ACK)\n");
    return sample.aht20_error || sample.sc8_error ? AIR_PARTIAL_READING : RT_EOK;
}
#endif

static int air(int argc, char **argv)
{
    if (argc == 1 || (argc == 2 && rt_strcmp(argv[1], "sensor") == 0))
    {
        const struct env_sample sample = env_sample_once();
        print_readings(&sample, argc == 2, RT_NULL);
        return sample.aht20_error || sample.sc8_error ? AIR_PARTIAL_READING : RT_EOK;
    }
    if (argc == 2 && rt_strcmp(argv[1], "classify") == 0)
        print_classification();
    else if (argc == 2 && rt_strcmp(argv[1], "watch") == 0)
        watch();
    else if (argc == 2 && rt_strcmp(argv[1], "help") == 0)
        print_help();
#ifdef BSP_USING_DX32_PM1AT
    else if (argc == 2 && rt_strcmp(argv[1], "send") == 0)
        return send_sample();
#endif
    else
    {
        rt_kprintf("air: unknown subcommand\n");
        print_help();
        return -RT_EINVAL;
    }
    return RT_EOK;
}
MSH_CMD_EXPORT(air, Read and rate ambient air or watch continuously);
