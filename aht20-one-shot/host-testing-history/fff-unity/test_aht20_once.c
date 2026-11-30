#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "fff.h"
#include "unity.h"
#include "rtthread.h"
#include "rthw.h"
#include "stm32f1xx_hal.h"

DEFINE_FFF_GLOBALS;
FAKE_VOID_FUNC(HAL_GPIO_WritePin, GPIO_TypeDef *, uint16_t, GPIO_PinState);
FAKE_VALUE_FUNC(GPIO_PinState, HAL_GPIO_ReadPin, GPIO_TypeDef *, uint16_t);
FAKE_VALUE_FUNC(uint32_t, rt_tick_get);
FAKE_VALUE_FUNC(uint32_t, rt_tick_from_millisecond, int32_t);
FAKE_VALUE_FUNC(long, rt_thread_mdelay, int32_t);
FAKE_VOID_FUNC(rt_hw_us_delay, uint32_t);
FAKE_VALUE_FUNC_VARARG(int, rt_kprintf, const char *, ...);

int run_msh(int argc);
GPIO_TypeDef port;
struct clocks clocks;
#define SCL GPIO_PIN_6
#define SDA GPIO_PIN_7
#define BASE_CRL 0x44484444u
#define BASE_ODR 0x0050u
#define BASE_RCC 0x4015u

enum { OK, CRC, NACK, SCL_STUCK, NOT_READY, BUSY, USAGE, RETRY, PIN_OWNER, MID_SCL_STUCK, I2C1_OWNER, COLD_START };
static const uint8_t trigger[] = {0x70, 0xac, 0x33, 0};
/* Captured from this board by the earlier SWD diagnostic, not made by the implementation. */
static const uint8_t captured[] = {24, 62, 189, 37, 207, 189, 225};
static int scenario, transaction, active, pulses, clocks_expected, read_len;
static unsigned ms, us, trigger_end_ms, trigger_count;
static unsigned falling_us, held_low_reads;
static int falling_pending, mid_fault, stop_attempted;
static char output[160];

static int level(unsigned pin) { return (port.ODR & pin) != 0; }
static int expect_data_bit(unsigned byte, unsigned n) { return (byte >> (7u - n)) & 1u; }

static void simulate_gpio_write(GPIO_TypeDef *gpio, uint16_t pins, GPIO_PinState state)
{
    int old_scl = level(SCL), old_sda = level(SDA);
    TEST_ASSERT_TRUE(gpio == GPIOB && (clocks.APB2ENR & RCC_APB2ENR_IOPBEN));
    TEST_ASSERT_TRUE(!(pins & ~(SCL | SDA)));
    if (state == GPIO_PIN_SET) gpio->ODR |= pins; else gpio->ODR &= ~pins;
    if ((gpio->CRL >> 24) != 0x66u || scenario == SCL_STUCK) return;
    if (old_scl && !level(SCL))
    {
        falling_pending = 1;
        falling_us = us;
    }
    if (active && !level(SCL) && old_sda != level(SDA))
        TEST_ASSERT_TRUE(!falling_pending && us - falling_us >= 5);
    if (mid_fault)
    {
        if (!old_scl && level(SCL)) stop_attempted = 1;
        return;
    }
    if (old_scl && level(SCL) && old_sda != level(SDA))
    {
        if (!level(SDA))
        {
            TEST_ASSERT_TRUE(!active);
            active = 1;
            pulses = 0;
            read_len = transaction == 0 ? 1 : transaction == 1 ? 0 : 7;
            clocks_expected = scenario == NACK ? 9 : read_len ? 9 * (1 + read_len) : 36;
            if (read_len == 7) TEST_ASSERT_TRUE(ms - trigger_end_ms >= 80);
        }
        else
        {
            TEST_ASSERT_TRUE(active && pulses == clocks_expected + 1);
            if (transaction == 1) { ++trigger_count; trigger_end_ms = ms; }
            active = 0;
            ++transaction;
        }
        return;
    }
    if (!active || old_scl || !level(SCL)) return;
    ++pulses;
    if (scenario == MID_SCL_STUCK && pulses == 4) { mid_fault = 1; return; }
    unsigned bit = (unsigned)(pulses - 1) % 9;
    unsigned byte = (unsigned)(pulses - 1) / 9;
    if (pulses == clocks_expected + 1) { TEST_ASSERT_TRUE(!level(SDA)); return; }
    TEST_ASSERT_TRUE(pulses <= clocks_expected);
    if (byte == 0 || !read_len)
    {
        unsigned sent = read_len ? 0x71 : trigger[byte];
        TEST_ASSERT_TRUE(level(SDA) == (bit == 8 ? 1 : expect_data_bit(sent, bit)));
    }
    else
    {
        /* Acknowledge all received bytes except the last one. */
        TEST_ASSERT_TRUE(level(SDA) == (bit < 8 || (int)byte == read_len));
    }
}

static GPIO_PinState simulate_gpio_read(GPIO_TypeDef *gpio, uint16_t pin)
{
    TEST_ASSERT_TRUE(gpio == GPIOB && (clocks.APB2ENR & RCC_APB2ENR_IOPBEN));
    if (pin == SCL && scenario == SCL_STUCK) return GPIO_PIN_RESET;
    if (pin == SCL && !level(SCL)) falling_pending = 0;
    if (pin == SCL && mid_fault && level(SCL)) { ++held_low_reads; return GPIO_PIN_RESET; }
    if (pin != SDA || !active || !level(SCL) || !level(SDA)) return (GPIO_PinState)level(pin);
    if (pulses == clocks_expected + 1) return GPIO_PIN_SET;
    unsigned byte = (unsigned)(pulses - 1) / 9;
    unsigned bit = (unsigned)(pulses - 1) % 9;
    if (byte == 0 || !read_len) return bit == 8 && scenario != NACK ? GPIO_PIN_RESET : GPIO_PIN_SET;
    if (bit == 8) return GPIO_PIN_SET;
    unsigned value = read_len == 1 ? (scenario == NOT_READY ? 0 : 0x18) : captured[byte - 1];
    if (read_len == 7 && byte == 1 && (scenario == BUSY || (scenario == RETRY && transaction == 2))) value |= 0x80;
    if (read_len == 7 && byte == 7 && scenario == CRC) value ^= 1;
    return (GPIO_PinState)expect_data_bit(value, bit);
}


static uint32_t simulated_tick(void) { return ms; }
static uint32_t ms_to_ticks(int32_t delay) { return (uint32_t)delay; }
static long advance_tick(int32_t delay) { ms += (unsigned)delay; return RT_EOK; }
static void delay_us(uint32_t delay) { us += delay; }

static int capture_print(const char *format, va_list args)
{
    return vsnprintf(output, sizeof(output), format, args);
}

void setUp(void)
{
    RESET_FAKE(HAL_GPIO_WritePin);
    RESET_FAKE(HAL_GPIO_ReadPin);
    RESET_FAKE(rt_tick_get);
    RESET_FAKE(rt_tick_from_millisecond);
    RESET_FAKE(rt_thread_mdelay);
    RESET_FAKE(rt_hw_us_delay);
    RESET_FAKE(rt_kprintf);
    FFF_RESET_HISTORY();
    HAL_GPIO_WritePin_fake.custom_fake = simulate_gpio_write;
    HAL_GPIO_ReadPin_fake.custom_fake = simulate_gpio_read;
    rt_tick_get_fake.custom_fake = simulated_tick;
    rt_tick_from_millisecond_fake.custom_fake = ms_to_ticks;
    rt_thread_mdelay_fake.custom_fake = advance_tick;
    rt_hw_us_delay_fake.custom_fake = delay_us;
    rt_kprintf_fake.custom_fake = capture_print;
    us = trigger_count = 0;
    transaction = active = 0;
    falling_us = held_low_reads = 0;
    falling_pending = mid_fault = stop_attempted = 0;
    output[0] = '\0';
}

void tearDown(void) {}

static const char expected_reading[] = "Temperature: 22.64 C, Humidity: 24.51 %RH\n";

static void exercise_command(int which, const char *expected_output, int expected_status,
                             int expected_transactions, unsigned expected_triggers)
{
    scenario = which;
    const unsigned initial_tick = which == COLD_START ? 0 : 1000;
    const uint32_t initial_rcc = BASE_RCC | (initial_tick == 0 ? RCC_APB2ENR_IOPBEN : 0);
    const uint32_t initial_apb1 = 0x10800000u | (which == I2C1_OWNER ? RCC_APB1ENR_I2C1EN : 0);
    const uint32_t initial_crl = which == PIN_OWNER ? (BASE_CRL ^ (1u << 24)) : BASE_CRL;
    clocks.APB1ENR = initial_apb1;
    clocks.APB2ENR = initial_rcc;
    port.CRL = initial_crl;
    port.ODR = BASE_ODR;
    ms = initial_tick;

    TEST_ASSERT_EQUAL_INT(expected_status, run_msh(which == USAGE ? 2 : 1));
    TEST_ASSERT_EQUAL_UINT(1, rt_kprintf_fake.call_count);
    TEST_ASSERT_EQUAL_STRING(expected_output, output);
    TEST_ASSERT_EQUAL_INT(expected_transactions, transaction);
    TEST_ASSERT_EQUAL_UINT(expected_triggers, trigger_count);
    TEST_ASSERT_EQUAL_HEX32(initial_apb1, clocks.APB1ENR);
    TEST_ASSERT_EQUAL_HEX32(initial_rcc, clocks.APB2ENR);
    TEST_ASSERT_EQUAL_HEX32(initial_crl, port.CRL);
    TEST_ASSERT_EQUAL_HEX32(BASE_ODR, port.ODR);
    if (which == MID_SCL_STUCK)
    {
        TEST_ASSERT_TRUE(active && mid_fault && stop_attempted);
        TEST_ASSERT_TRUE(held_low_reads > 40 && held_low_reads <= 80);
    }
    else
        TEST_ASSERT_FALSE(active);
    if (which == USAGE || which == PIN_OWNER || which == I2C1_OWNER)
    {
        TEST_ASSERT_EQUAL_UINT(0, HAL_GPIO_WritePin_fake.call_count);
        TEST_ASSERT_EQUAL_UINT(0, rt_thread_mdelay_fake.call_count);
    }
    if (which == SCL_STUCK)
        TEST_ASSERT_TRUE(us > 0 && us <= 250);
    if (which == BUSY)
        TEST_ASSERT_TRUE(ms - initial_tick < 125);
    if (initial_tick == 0)
        TEST_ASSERT_GREATER_OR_EQUAL_INT(100, rt_thread_mdelay_fake.arg0_history[0]);
}

static void test_one_sample_from_captured_frame(void)
{ exercise_command(OK, expected_reading, RT_EOK, 3, 1); }
static void test_startup_wait_and_preserve_active_gpio_clock(void)
{ exercise_command(COLD_START, expected_reading, RT_EOK, 3, 1); }
static void test_busy_poll_does_not_retrigger_conversion(void)
{ exercise_command(RETRY, expected_reading, RT_EOK, 4, 1); }
static void test_reject_bad_crc(void)
{ exercise_command(CRC, "aht20: CRC mismatch\n", -RT_ERROR, 3, 1); }
static void test_report_address_nack_and_stop(void)
{ exercise_command(NACK, "aht20: no ACK at 0x38\n", -RT_ERROR, 1, 0); }
static void test_clock_stuck_before_start_is_bounded(void)
{ exercise_command(SCL_STUCK, "aht20: I2C bus held low\n", -RT_ERROR, 0, 0); }
static void test_clock_stuck_during_frame_still_releases_gpio(void)
{ exercise_command(MID_SCL_STUCK, "aht20: I2C bus held low\n", -RT_ERROR, 0, 0); }
static void test_uncalibrated_sensor_is_not_triggered(void)
{ exercise_command(NOT_READY, "aht20: sensor not calibrated\n", -RT_ERROR, 1, 0); }
static void test_stuck_busy_is_bounded_and_uses_one_trigger(void)
{ exercise_command(BUSY, "aht20: measurement timeout\n", -RT_ERROR, 7, 1); }
static void test_invalid_arguments_do_not_touch_gpio(void)
{ exercise_command(USAGE, "Usage: aht20\n", -RT_EINVAL, 0, 0); }
static void test_refuse_configured_gpio(void)
{ exercise_command(PIN_OWNER, "aht20: PB6/PB7 already configured\n", -RT_EBUSY, 0, 0); }
static void test_refuse_enabled_i2c1(void)
{ exercise_command(I2C1_OWNER, "aht20: I2C1 already enabled\n", -RT_EBUSY, 0, 0); }

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_one_sample_from_captured_frame);
    RUN_TEST(test_startup_wait_and_preserve_active_gpio_clock);
    RUN_TEST(test_busy_poll_does_not_retrigger_conversion);
    RUN_TEST(test_reject_bad_crc);
    RUN_TEST(test_report_address_nack_and_stop);
    RUN_TEST(test_clock_stuck_before_start_is_bounded);
    RUN_TEST(test_clock_stuck_during_frame_still_releases_gpio);
    RUN_TEST(test_uncalibrated_sensor_is_not_triggered);
    RUN_TEST(test_stuck_busy_is_bounded_and_uses_one_trigger);
    RUN_TEST(test_invalid_arguments_do_not_touch_gpio);
    RUN_TEST(test_refuse_configured_gpio);
    RUN_TEST(test_refuse_enabled_i2c1);
    return UNITY_END();
}
