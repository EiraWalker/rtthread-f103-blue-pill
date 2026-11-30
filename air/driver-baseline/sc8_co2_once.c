#include <rtthread.h>
#include <finsh.h>
#include <stm32f1xx_hal.h>

#define SC8_BAUD 9600U
#define SC8_REPLY_SIZE 14U
#define SC8_MIN_PPM 400U
#define SC8_MAX_PPM 5000U
#define SC8_TX_TIMEOUT_MS 30
#define SC8_REPLY_TIMEOUT_MS 1000
#define SC8_GPIO_MASK (0xffU << 8)
#define SC8_GPIO_FREE (0x44U << 8) /* PA2 and PA3 floating inputs before use. */
#define SC8_GPIO_UART (0x4aU << 8) /* PA2 2 MHz AF push-pull; PA3 floating RX. */

static const uint8_t sc8_request[] = {0x64, 0x69, 0x03, 0x5e, 0x4e};

enum sc8_result
{
    SC8_OK,
    SC8_PORT_BUSY,
    SC8_PINS_BUSY,
    SC8_BAD_CLOCK,
    SC8_TX_TIMEOUT,
    SC8_RX_TIMEOUT,
    SC8_BAD_CRC,
};

static uint16_t sc8_crc16(const uint8_t *data, unsigned int size)
{
    uint16_t crc = 0xffffU;
    unsigned int i;
    while (size-- != 0)
    {
        crc ^= *data++;
        for (i = 0; i < 8U; ++i)
            crc = (uint16_t)((crc >> 1) ^ ((crc & 1U) ? 0xa001U : 0U));
    }
    return crc;
}

static int tx_ready(uint32_t flag, rt_tick_t started, rt_tick_t timeout)
{
    do
    {
        if (USART2->SR & flag)
            return 1;
    } while ((rt_tick_t)(rt_tick_get() - started) < timeout);
    return 0;
}

static int transmit_query(void)
{
    const rt_tick_t started = rt_tick_get();
    const rt_tick_t timeout = rt_tick_from_millisecond(SC8_TX_TIMEOUT_MS);
    unsigned int i;

    for (i = 0; i < sizeof(sc8_request); ++i)
    {
        if (!tx_ready(USART_SR_TXE, started, timeout))
            return 0;
        USART2->DR = sc8_request[i];
    }
    return tx_ready(USART_SR_TC, started, timeout);
}

static enum sc8_result receive_query_reply(unsigned int *ppm)
{
    uint8_t frame[SC8_REPLY_SIZE];
    unsigned int used = 0;
    int bad_crc = 0;
    const rt_tick_t started = rt_tick_get();
    const rt_tick_t timeout = rt_tick_from_millisecond(SC8_REPLY_TIMEOUT_MS);

    /* Do not sleep between bytes: F103 has one RX data register, not a FIFO.
     * Interrupts and higher-priority RT-Thread work remain enabled. */
    while ((rt_tick_t)(rt_tick_get() - started) < timeout)
    {
        const uint32_t status = USART2->SR;
        uint8_t value;
        uint16_t expected;
        if (!(status & (USART_SR_RXNE | USART_SR_ORE | USART_SR_FE | USART_SR_NE | USART_SR_PE)))
            continue;
        value = (uint8_t)USART2->DR;
        if (status & (USART_SR_ORE | USART_SR_FE | USART_SR_NE | USART_SR_PE))
        {
            used = 0;
            continue;
        }
        /* A sliding window resynchronizes after partial replies or 42 4D streaming frames. */
        if (used == sizeof(frame))
        {
            rt_memmove(frame, frame + 1, sizeof(frame) - 1U);
            --used;
        }
        frame[used++] = value;
        if (used != sizeof(frame) || frame[0] != sc8_request[0] ||
            frame[1] != sc8_request[1] || frame[2] != sc8_request[2])
            continue;
        expected = (uint16_t)((uint16_t)frame[12] | ((uint16_t)frame[13] << 8));
        if (sc8_crc16(frame, 12) != expected)
        {
            bad_crc = 1;
            continue;
        }
        *ppm = (unsigned int)frame[4] | ((unsigned int)frame[5] << 8);
        return SC8_OK;
    }
    return bad_crc ? SC8_BAD_CRC : SC8_RX_TIMEOUT;
}

static enum sc8_result query_co2(unsigned int *ppm)
{
    uint32_t crl, brr, old_brr, old_cr1, old_cr2, old_cr3;
    enum sc8_result result;

    if (RCC->APB1ENR & RCC_APB1ENR_USART2EN)
        return SC8_PORT_BUSY;
    if ((RCC->APB2ENR & (RCC_APB2ENR_IOPAEN | RCC_APB2ENR_AFIOEN)) !=
        (RCC_APB2ENR_IOPAEN | RCC_APB2ENR_AFIOEN))
        return SC8_PINS_BUSY;
    crl = GPIOA->CRL;
    if ((crl & SC8_GPIO_MASK) != SC8_GPIO_FREE || (AFIO->MAPR & AFIO_MAPR_USART2_REMAP))
        return SC8_PINS_BUSY;
    brr = (HAL_RCC_GetPCLK1Freq() + SC8_BAUD / 2U) / SC8_BAUD;
    if (brr < 16U || brr > 0xffffU)
        return SC8_BAD_CLOCK;

    __HAL_RCC_USART2_CLK_ENABLE();
    old_cr1 = USART2->CR1;
    if (old_cr1 & USART_CR1_UE)
    {
        __HAL_RCC_USART2_CLK_DISABLE();
        return SC8_PORT_BUSY;
    }
    old_brr = USART2->BRR;
    old_cr2 = USART2->CR2;
    old_cr3 = USART2->CR3;
    USART2->BRR = brr;
    USART2->CR2 = 0;
    USART2->CR3 = 0;
    (void)USART2->SR;
    (void)USART2->DR;
    USART2->CR1 = USART_CR1_UE | USART_CR1_RE | USART_CR1_TE;
    GPIOA->CRL = (crl & ~SC8_GPIO_MASK) | SC8_GPIO_UART;

    result = transmit_query() ? receive_query_reply(ppm) : SC8_TX_TIMEOUT;

    GPIOA->CRL = (GPIOA->CRL & ~SC8_GPIO_MASK) | (crl & SC8_GPIO_MASK);
    USART2->CR1 = 0;
    (void)USART2->SR;
    (void)USART2->DR;
    USART2->BRR = old_brr;
    USART2->CR2 = old_cr2;
    USART2->CR3 = old_cr3;
    USART2->CR1 = old_cr1;
    __HAL_RCC_USART2_CLK_DISABLE();
    return result;
}

static int sc8(int argc, char **argv)
{
    unsigned int ppm;
    enum sc8_result result;
    const char *error;
    (void)argv;

    if (argc != 1)
    {
        rt_kprintf("Usage: sc8\n");
        return -RT_EINVAL;
    }
    result = query_co2(&ppm);
    switch (result)
    {
    case SC8_OK:
        if (ppm < SC8_MIN_PPM || ppm > SC8_MAX_PPM)
            rt_kprintf("CO2: %u ppm (outside 400-5000 ppm spec)\n", ppm);
        else
            rt_kprintf("CO2: %u ppm\n", ppm);
        return RT_EOK;
    case SC8_PORT_BUSY: error = "USART2 already enabled"; break;
    case SC8_PINS_BUSY: error = "PA2/PA3 not available"; break;
    case SC8_BAD_CLOCK: error = "invalid USART2 clock"; break;
    case SC8_TX_TIMEOUT: error = "transmit timeout"; break;
    case SC8_BAD_CRC: error = "bad reply CRC"; break;
    default: error = "response timeout"; break;
    }
    rt_kprintf("sc8: %s\n", error);
    return -RT_ERROR;
}
MSH_CMD_EXPORT(sc8, Query SC8 CO2 concentration once via USART2);
