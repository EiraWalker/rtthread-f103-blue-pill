#include <rtthread.h>
#include <finsh.h>
#include <stm32f1xx_hal.h>

#define AHT20_ADDR8 (0x38U << 1)
#define AHT20_HARDWARE_HZ 100000U
#define AHT20_XFER_TIMEOUT_MS 25U
#define AHT20_BUSY_MASK 0x80U
#define AHT20_READY_MASK 0x18U
#define I2C1_PIN_MASK (0xffU << 24)
#define I2C1_PIN_INPUT (0x44U << 24)
#define I2C1_PIN_AF_OD (0xeeU << 24) /* F1: 2 MHz alternate-function open drain. */

static uint8_t aht20_hw_crc(const uint8_t *frame)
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

static const char *aht20_hw_error(const I2C_HandleTypeDef *bus)
{
    if (bus->ErrorCode & HAL_I2C_ERROR_AF)
        return "no ACK at 0x38";
    if (bus->ErrorCode & HAL_I2C_ERROR_TIMEOUT)
        return "I2C1 timeout";
    return "I2C1 transfer failed";
}

static const char *aht20_hw_sample(I2C_HandleTypeDef *bus, uint8_t frame[7])
{
    uint8_t trigger[] = {0xac, 0x33, 0x00};
    uint8_t status;
    unsigned int attempt;

    if (rt_tick_get() < rt_tick_from_millisecond(100))
        rt_thread_mdelay(101);
    if (HAL_I2C_Master_Receive(bus, AHT20_ADDR8, &status, 1U, AHT20_XFER_TIMEOUT_MS) != HAL_OK)
        return aht20_hw_error(bus);
    if ((status & AHT20_READY_MASK) != AHT20_READY_MASK)
        return "sensor not calibrated";
    if (status & AHT20_BUSY_MASK)
        return "sensor already busy";

    rt_thread_mdelay(11);
    if (HAL_I2C_Master_Transmit(bus, AHT20_ADDR8, trigger, sizeof(trigger), AHT20_XFER_TIMEOUT_MS) != HAL_OK)
        return aht20_hw_error(bus);
    rt_thread_mdelay(81);
    for (attempt = 0; attempt < 5U; ++attempt)
    {
        if (HAL_I2C_Master_Receive(bus, AHT20_ADDR8, frame, 7U, AHT20_XFER_TIMEOUT_MS) != HAL_OK)
            return aht20_hw_error(bus);
        if (!(frame[0] & AHT20_BUSY_MASK))
        {
            if (aht20_hw_crc(frame) != frame[6])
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

static const char *aht20_hw_read(uint8_t frame[7])
{
    I2C_HandleTypeDef bus = {0};
    uint32_t gpio_clock, crl;
    const char *failure;

    if (RCC->APB1ENR & RCC_APB1ENR_I2C1EN)
        return "I2C1 already enabled";
    if (!(RCC->APB2ENR & RCC_APB2ENR_AFIOEN) || (AFIO->MAPR & AFIO_MAPR_I2C1_REMAP))
        return "I2C1 PB6/PB7 mapping unavailable";

    gpio_clock = RCC->APB2ENR & RCC_APB2ENR_IOPBEN;
    __HAL_RCC_GPIOB_CLK_ENABLE();
    crl = GPIOB->CRL;
    if ((crl & I2C1_PIN_MASK) != I2C1_PIN_INPUT)
    {
        failure = "PB6/PB7 already configured";
        goto gpio_done;
    }
    if ((GPIOB->IDR & (GPIO_PIN_6 | GPIO_PIN_7)) != (GPIO_PIN_6 | GPIO_PIN_7))
    {
        failure = "I2C bus held low";
        goto gpio_done;
    }

    bus.Instance = I2C1;
    bus.Init.ClockSpeed = AHT20_HARDWARE_HZ;
    bus.Init.DutyCycle = I2C_DUTYCYCLE_2;
    bus.Init.AddressingMode = I2C_ADDRESSINGMODE_7BIT;
    bus.Init.DualAddressMode = I2C_DUALADDRESS_DISABLE;
    bus.Init.GeneralCallMode = I2C_GENERALCALL_DISABLE;
    bus.Init.NoStretchMode = I2C_NOSTRETCH_DISABLE;
    __HAL_RCC_I2C1_CLK_ENABLE();
    GPIOB->CRL = (crl & ~I2C1_PIN_MASK) | I2C1_PIN_AF_OD;
    failure = HAL_I2C_Init(&bus) == HAL_OK ? aht20_hw_sample(&bus, frame) : "I2C1 init failed";

    /* Disconnect the pins, reset only the exclusive I2C1 block, then gate it off.
     * The legacy aht20 command expects the original floating inputs and clock. */
    GPIOB->CRL = (GPIOB->CRL & ~I2C1_PIN_MASK) | (crl & I2C1_PIN_MASK);
    __HAL_I2C_DISABLE(&bus);
    I2C1->CR1 = I2C_CR1_SWRST;
    I2C1->CR1 = 0;
    __HAL_RCC_I2C1_CLK_DISABLE();

gpio_done:
    if (!gpio_clock)
        __HAL_RCC_GPIOB_CLK_DISABLE();
    return failure;
}

static int aht20_hw(int argc, char **argv)
{
    uint8_t frame[7];
    uint32_t raw_rh, raw_temp;
    unsigned int rh_centi, abs_temp;
    int temp_centi;
    const char *failure;
    (void)argv;

    if (argc != 1)
    {
        rt_kprintf("Usage: aht20_hw\n");
        return -RT_EINVAL;
    }
    failure = aht20_hw_read(frame);
    if (failure != RT_NULL)
    {
        rt_kprintf("aht20_hw: %s\n", failure);
        return -RT_ERROR;
    }
    raw_rh = ((uint32_t)frame[1] << 12) | ((uint32_t)frame[2] << 4) | (frame[3] >> 4);
    raw_temp = ((uint32_t)(frame[3] & 0x0fU) << 16) | ((uint32_t)frame[4] << 8) | frame[5];
    rh_centi = (unsigned int)(((uint64_t)raw_rh * 10000U + (1U << 19)) >> 20);
    temp_centi = (int)(((uint64_t)raw_temp * 20000U + (1U << 19)) >> 20) - 5000;
    abs_temp = (unsigned int)(temp_centi < 0 ? -temp_centi : temp_centi);
    rt_kprintf("Temperature: %s%u.%02u C, Humidity: %u.%02u %%RH\n",
               temp_centi < 0 ? "-" : "", abs_temp / 100U, abs_temp % 100U,
               rh_centi / 100U, rh_centi % 100U);
    return RT_EOK;
}
MSH_CMD_EXPORT(aht20_hw, Read ambient temperature and humidity once via hardware I2C1);
