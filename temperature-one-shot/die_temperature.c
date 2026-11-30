#include <rtthread.h>
#include <finsh.h>
#include <stm32f1xx_hal.h>

/* ADC1 is unused by the Nano BSP. Keep its clock and sensor off between commands. */
static int adc1_wait(volatile uint32_t *reg, uint32_t mask, uint32_t expected)
{
    const rt_tick_t start = rt_tick_get();
    const rt_tick_t timeout = rt_tick_from_millisecond(10);

    while ((*reg & mask) != expected)
    {
        if (rt_tick_get() - start >= timeout)
            return -RT_ETIMEOUT;
    }
    return RT_EOK;
}

static int sample_die_adc(uint32_t *raw)
{
    int result;

    __HAL_RCC_ADC1_CLK_ENABLE();
    ADC1->CR1 = 0;
    ADC1->SR = 0;
    ADC1->SQR1 = 0; /* One regular conversion, right-aligned. */
    ADC1->SQR3 = 16U << ADC_SQR3_SQ1_Pos;
    ADC1->SMPR1 = ADC_SMPR1_SMP16; /* 239.5 cycles at 12 MHz. */
    ADC1->CR2 = ADC_CR2_EXTSEL | ADC_CR2_EXTTRIG | ADC_CR2_TSVREFE | ADC_CR2_ADON;

    /* Wait for both the ADC and the internal sensor to stabilize. */
    rt_thread_mdelay(2);
    ADC1->CR2 |= ADC_CR2_RSTCAL;
    result = adc1_wait(&ADC1->CR2, ADC_CR2_RSTCAL, 0);
    if (result != RT_EOK)
        goto done;

    ADC1->CR2 |= ADC_CR2_CAL;
    result = adc1_wait(&ADC1->CR2, ADC_CR2_CAL, 0);
    if (result != RT_EOK)
        goto done;

    ADC1->CR2 |= ADC_CR2_SWSTART;
    result = adc1_wait(&ADC1->SR, ADC_SR_EOC, ADC_SR_EOC);
    if (result == RT_EOK)
        *raw = ADC1->DR & 0xfffU;

done:
    ADC1->CR2 = 0;
    __HAL_RCC_ADC1_CLK_DISABLE();
    return result;
}

static int temp(int argc, char **argv)
{
    uint32_t raw;
    int result;
    int delta;
    int degrees;
    (void)argv;

    if (argc != 1)
    {
        rt_kprintf("Usage: temp\n");
        return -RT_EINVAL;
    }

    result = sample_die_adc(&raw);
    if (result != RT_EOK)
    {
        rt_kprintf("temp: ADC1 timeout\n");
        return result;
    }

    /* STM32F103 typical V25=1.43 V, Avg_Slope=4.3 mV/C; assumed VDDA=3.3 V. */
    delta = 14300 - (int)((raw * 33000U + 2047U) / 4095U);
    degrees = 25 + (delta + (delta < 0 ? -21 : 21)) / 43;
    rt_kprintf("die_est=%d C adc_raw=%u\n", degrees, (unsigned int)raw);
    return RT_EOK;
}
MSH_CMD_EXPORT(temp, Read the on-chip temperature once);