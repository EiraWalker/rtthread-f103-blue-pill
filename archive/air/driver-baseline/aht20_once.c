#include <rtthread.h>
#include <rthw.h>
#include <finsh.h>
#include <stm32f1xx_hal.h>

#define AHT20_ADDRESS 0x38U
#define AHT20_BUSY 0x80U
#define AHT20_READY_MASK 0x18U
#define SCL GPIO_PIN_6
#define SDA GPIO_PIN_7
#define PIN_PAIR (SCL | SDA)
#define PAIR_CONFIG_MASK (0xffU << 24)
#define PAIR_OPEN_DRAIN (0x66U << 24) /* F1: 2 MHz general-purpose open drain. */
#define PAIR_FLOATING_INPUT (0x44U << 24)
#define PHASE_US 5U

/* This Nano BSP has no I2C device stack. Use only PB6/PB7 and the module's pull-ups. */
static void line_set(uint16_t pin, int release)
{
    HAL_GPIO_WritePin(GPIOB, pin, release ? GPIO_PIN_SET : GPIO_PIN_RESET);
}

static int line_high(uint16_t pin)
{
    return HAL_GPIO_ReadPin(GPIOB, pin) == GPIO_PIN_SET;
}

static int clock_set(int release)
{
    unsigned int i;
    line_set(SCL, release);
    for (i = 0; i < 40U; ++i)
    {
        if (line_high(SCL) == release)
        {
            /* Hold SDA stable after the confirmed SCL edge, not just the GPIO write. */
            rt_hw_us_delay(PHASE_US);
            return RT_EOK;
        }
        rt_hw_us_delay(PHASE_US);
    }
    return -RT_ETIMEOUT;
}

/* With SCL low, set/release SDA, clock one bit, sample it, then lower SCL. */
static int bit_cycle(int release)
{
    int value;
    int low_result;
    line_set(SDA, release);
    rt_hw_us_delay(PHASE_US);
    value = clock_set(1);
    if (value == RT_EOK)
        value = line_high(SDA);
    low_result = clock_set(0);
    return low_result != RT_EOK && value >= 0 ? low_result : value;
}

static int send_byte(uint8_t value)
{
    unsigned int bit;
    int result;
    for (bit = 0x80U; bit != 0; bit >>= 1)
    {
        result = bit_cycle((value & bit) != 0);
        if (result < 0)
            return result;
    }
    result = bit_cycle(1);
    return result > 0 ? -RT_EIO : result;
}

static int receive_byte(uint8_t *value, int last)
{
    unsigned int i;
    uint8_t byte = 0;
    int result;
    for (i = 0; i < 8U; ++i)
    {
        result = bit_cycle(1);
        if (result < 0)
            return result;
        byte = (uint8_t)((byte << 1) | result);
    }
    result = bit_cycle(last);
    if (result < 0)
        return result;
    *value = byte;
    return RT_EOK;
}

/* Exactly one of tx (write) and rx (read) is non-null. */
static int transaction(const uint8_t *tx, uint8_t *rx, unsigned int len)
{
    unsigned int i;
    int result;
    int stop_result;

    line_set(SDA, 1);
    result = clock_set(1);
    if (result != RT_EOK)
        return result;
    if (!line_high(SDA))
        return -RT_EBUSY;
    line_set(SDA, 0); /* START */
    rt_hw_us_delay(PHASE_US);
    result = clock_set(0);
    if (result == RT_EOK)
        result = send_byte((uint8_t)((AHT20_ADDRESS << 1) | (rx != RT_NULL)));
    for (i = 0; result == RT_EOK && i < len; ++i)
        result = rx != RT_NULL ? receive_byte(&rx[i], i + 1U == len) : send_byte(tx[i]);

    stop_result = clock_set(0);
    if (stop_result == RT_EOK)
    {
        line_set(SDA, 0);
        rt_hw_us_delay(PHASE_US);
        stop_result = clock_set(1);
    }
    line_set(SDA, 1); /* STOP on success; release the bus even if SCL failed. */
    line_set(SCL, 1);
    rt_hw_us_delay(PHASE_US);
    if (result != RT_EOK)
        return result;
    if (stop_result != RT_EOK)
        return stop_result;
    return line_high(SDA) ? RT_EOK : -RT_EBUSY;
}

static uint8_t aht20_crc(const uint8_t *frame)
{
    uint8_t crc = 0xffU;
    unsigned int i, bit;
    for (i = 0; i < 6U; ++i)
    {
        crc ^= frame[i];
        for (bit = 0; bit < 8U; ++bit)
            crc = (uint8_t)((crc << 1) ^ ((crc & 0x80U) ? 0x31U : 0U));
    }
    return crc;
}

static const char *sample_once(uint8_t frame[7])
{
    static const uint8_t trigger[] = {0xac, 0x33, 0x00};
    unsigned int attempt;
    uint8_t status;
    int result;

    if (rt_tick_get() < rt_tick_from_millisecond(100))
        rt_thread_mdelay(101); /* Sensor power-up; normally already elapsed by the MSH prompt. */
    result = transaction(RT_NULL, &status, 1);
    if (result == -RT_EIO)
        return "no ACK at 0x38";
    if (result != RT_EOK)
        return "I2C bus held low";
    if ((status & AHT20_READY_MASK) != AHT20_READY_MASK)
        return "sensor not calibrated";
    if (status & AHT20_BUSY)
        return "sensor already busy";

    rt_thread_mdelay(11);
    if (transaction(trigger, RT_NULL, sizeof(trigger)) != RT_EOK)
        return "I2C measurement command failed";
    rt_thread_mdelay(81);
    for (attempt = 0; attempt < 5U; ++attempt)
    {
        /* One read transaction per poll: use the status and data in the same frame. */
        if (transaction(RT_NULL, frame, 7) != RT_EOK)
            return "I2C measurement read failed";
        if (!(frame[0] & AHT20_BUSY))
        {
            if (aht20_crc(frame) != frame[6])
                return "CRC mismatch";
            if ((frame[0] & AHT20_READY_MASK) != AHT20_READY_MASK)
                return "sensor not calibrated";
            return RT_NULL;
        }
        if (attempt + 1U < 5U)
            rt_thread_mdelay(6);
    }
    return "measurement timeout";
}

static int aht20(int argc, char **argv)
{
    uint8_t frame[7];
    uint32_t old_crl, old_output, gpio_clock;
    uint32_t raw_rh, raw_temp;
    unsigned int rh_centi, abs_temp;
    int temp_centi;
    const char *failure;
    (void)argv;

    if (argc != 1)
    {
        rt_kprintf("Usage: aht20\n");
        return -RT_EINVAL;
    }
    if (RCC->APB1ENR & RCC_APB1ENR_I2C1EN)
    {
        rt_kprintf("aht20: I2C1 already enabled\n");
        return -RT_EBUSY;
    }
    gpio_clock = RCC->APB2ENR & RCC_APB2ENR_IOPBEN;
    __HAL_RCC_GPIOB_CLK_ENABLE();
    old_crl = GPIOB->CRL;
    if ((old_crl & PAIR_CONFIG_MASK) != PAIR_FLOATING_INPUT)
    {
        if (!gpio_clock)
            __HAL_RCC_GPIOB_CLK_DISABLE();
        rt_kprintf("aht20: PB6/PB7 already configured\n");
        return -RT_EBUSY;
    }
    old_output = GPIOB->ODR;
    line_set(PIN_PAIR, 1); /* Preload release before switching to open drain. */
    GPIOB->CRL = (old_crl & ~PAIR_CONFIG_MASK) | PAIR_OPEN_DRAIN;
    failure = sample_once(frame);
    GPIOB->CRL = (GPIOB->CRL & ~PAIR_CONFIG_MASK) | (old_crl & PAIR_CONFIG_MASK);
    line_set(SCL, (old_output & SCL) != 0);
    line_set(SDA, (old_output & SDA) != 0);
    if (!gpio_clock)
        __HAL_RCC_GPIOB_CLK_DISABLE();

    if (failure != RT_NULL)
    {
        rt_kprintf("aht20: %s\n", failure);
        return -RT_ERROR;
    }
    raw_rh = ((uint32_t)frame[1] << 12) | ((uint32_t)frame[2] << 4) | (frame[3] >> 4);
    raw_temp = ((uint32_t)(frame[3] & 0x0fU) << 16) | ((uint32_t)frame[4] << 8) | frame[5];
    /* Use exact power-of-two scaling and round to hundredths without printf floats. */
    rh_centi = (unsigned int)(((uint64_t)raw_rh * 10000U + (1U << 19)) >> 20);
    temp_centi = (int)(((uint64_t)raw_temp * 20000U + (1U << 19)) >> 20) - 5000;
    abs_temp = (unsigned int)(temp_centi < 0 ? -temp_centi : temp_centi);
    rt_kprintf("Temperature: %s%u.%02u C, Humidity: %u.%02u %%RH\n",
               temp_centi < 0 ? "-" : "", abs_temp / 100U, abs_temp % 100U,
               rh_centi / 100U, rh_centi % 100U);
    return RT_EOK;
}
MSH_CMD_EXPORT(aht20, Read ambient temperature and humidity once);
