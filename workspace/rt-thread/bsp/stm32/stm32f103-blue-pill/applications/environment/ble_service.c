/* SPDX-License-Identifier: Apache-2.0 */
#include "env_service.h"

#ifdef BSP_USING_DX32_PM1AT
#include "ble_service.h"
#include "dx32_ble.h"

/* The BSP's tiny printf does not enable %llu. */
static const char *decimal_u64(char digits[21], uint64_t value)
{
    char *at = digits + 20;

    *at = '\0';
    do
    {
        *--at = '0' + (value % 10U);
        value /= 10U;
    } while (value);
    return at;
}

rt_err_t ble_service_send_snapshot(const struct env_snapshot *snapshot)
{
    const struct env_sample *sample = &snapshot->sample;
    char temp[12] = "null", rh[11] = "null", co2[11] = "null";
    char elapsed[21], record[128];
    int size;

    if (sample->aht20_error == RT_NULL)
    {
        rt_snprintf(temp, sizeof(temp), "%d", sample->climate.temp_centi);
        rt_snprintf(rh, sizeof(rh), "%u", sample->climate.rh_centi);
    }
    if (sample->sc8_error == RT_NULL)
        rt_snprintf(co2, sizeof(co2), "%u", sample->co2_ppm);
    size = rt_snprintf(record, sizeof(record),
                       "@AIR {\"v\":2,\"sequence\":%u,\"elapsed_ms\":%s,"
                       "\"temp_centi\":%s,\"rh_centi\":%s,\"co2_ppm\":%s}\n",
                       (unsigned int)snapshot->sequence, decimal_u64(elapsed, snapshot->elapsed_ms),
                       temp, rh, co2);
    if (size <= 0 || size >= (int)sizeof(record))
        return -RT_EINVAL;
    return bluepill_dx32_write_record(record, size);
}
#endif
