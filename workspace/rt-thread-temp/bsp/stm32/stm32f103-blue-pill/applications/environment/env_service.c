#include "env_service.h"
#include "drivers/sc8.h"

struct env_sample env_sample_once(void)
{
    struct env_sample sample = {0};
    sample.aht20_error = aht20_read(&sample.climate);
    sample.sc8_error = sc8_read_ppm(&sample.co2_ppm);
    return sample;
}
