#include <stdbool.h>
#include <stdint.h>
#include <rtthread.h>
#include <rthw.h>
#include <finsh.h>
#include <msh.h>
#include <stm32f1xx_hal.h>
#include <unity.h>

/* These MMIO addresses are mapped only in the Renode test platform. */
#define GPIO_MODE  (*(volatile uint32_t *)0x60000000U)
#define GPIO_TRIG  (*(volatile const uint32_t *)0x60000004U)
#define HW_MODE    (*(volatile uint32_t *)0x60000020U)
#define HW_TRIG    (*(volatile const uint32_t *)0x60000024U)
#define HW_STATUS  (*(volatile const uint32_t *)0x60000028U)
#define HW_FRAME   (*(volatile const uint32_t *)0x6000002cU)
#define HW_FAULTS  (*(volatile const uint32_t *)0x60000030U)
#define HW_ID      (*(volatile const uint32_t *)0x60000034U)
#define HW_TOTAL   (*(volatile const uint32_t *)0x60000038U)

static bool capture;
static char output[256];
static unsigned int output_pos;
static const char reading[] = "Temperature: 22.64 C, Humidity: 24.51 %RH\n";

bool __real_bluepill_st_cdc_console_output(const char *text);

bool __wrap_bluepill_st_cdc_console_output(const char *text)
{
    if (capture)
    {
        const char *p = text;
        while (*p && output_pos < sizeof(output) - 1U)
            output[output_pos++] = *p++;
        output[output_pos] = '\0';
    }
    return __real_bluepill_st_cdc_console_output(text);
}

void renode_unity_putc(char c)
{
    char text[] = {c, '\0'};
    rt_hw_console_output(text);
}

struct state
{
    uint32_t apb1en, apb2en, apb1rst, mapr, crl, odr;
};
static struct state original;

static struct state snapshot(void)
{
    struct state s;
    s.apb1en = RCC->APB1ENR;
    s.apb2en = RCC->APB2ENR;
    s.apb1rst = RCC->APB1RSTR;
    s.mapr = AFIO->MAPR;
    __HAL_RCC_GPIOB_CLK_ENABLE();
    s.crl = GPIOB->CRL;
    s.odr = GPIOB->ODR;
    RCC->APB2ENR = s.apb2en;
    return s;
}

void setUp(void)
{
    capture = false;
    HW_MODE = 0;
    GPIO_MODE = 0;
    original = snapshot();
}

void tearDown(void)
{
    capture = false;
    __HAL_RCC_GPIOB_CLK_ENABLE();
    GPIOB->ODR = original.odr;
    GPIOB->CRL = original.crl;
    RCC->APB2ENR = original.apb2en;
    HW_MODE = 0;
    GPIO_MODE = 0;
}

static void exercise(const char *command, const char *message, int expected,
                     uint32_t triggers, uint32_t statuses, uint32_t frames, uint32_t gpio_triggers)
{
    const struct state before = snapshot();
    const rt_size_t length = rt_strlen(command);
    char line[32];
    struct state after;
    int actual;
    TEST_ASSERT_TRUE(length < sizeof(line));
    rt_memcpy(line, command, length + 1U);
    output_pos = 0;
    output[0] = '\0';
    capture = true;
    actual = msh_exec(line, length);
    capture = false;
    after = snapshot();
    TEST_ASSERT_EQUAL_INT(expected, actual);
    TEST_ASSERT_EQUAL_UINT32(triggers, HW_TRIG);
    TEST_ASSERT_EQUAL_UINT32(statuses, HW_STATUS);
    TEST_ASSERT_EQUAL_UINT32(frames, HW_FRAME);
    TEST_ASSERT_EQUAL_UINT32(triggers + statuses + frames, HW_TOTAL);
    TEST_ASSERT_EQUAL_UINT32(0U, HW_FAULTS);
    TEST_ASSERT_EQUAL_UINT32(gpio_triggers, GPIO_TRIG);
    TEST_ASSERT_EQUAL_HEX32(before.apb1en, after.apb1en);
    TEST_ASSERT_EQUAL_HEX32(before.apb2en, after.apb2en);
    TEST_ASSERT_EQUAL_HEX32(before.apb1rst, after.apb1rst);
    TEST_ASSERT_EQUAL_HEX32(before.mapr, after.mapr);
    TEST_ASSERT_EQUAL_HEX32(before.crl, after.crl);
    TEST_ASSERT_EQUAL_HEX32(before.odr, after.odr);
    if (expected == RT_EOK)
        TEST_ASSERT_EQUAL_STRING(message, output);
    else
    {
        TEST_ASSERT_NOT_NULL(rt_strstr(output, message));
        TEST_ASSERT_NULL(rt_strstr(output, "Temperature:"));
    }
}

static void test_single_hardware_sample(void)
{
    exercise("aht20_hw", reading, RT_EOK, 1, 1, 2, 0);
}

static void test_preregistered_gpio_is_restored(void)
{
    __HAL_RCC_GPIOB_CLK_ENABLE();
    GPIOB->CRL = (GPIOB->CRL & ~0xf000U) | 0x2000U; /* An unrelated PB3 owner. */
    GPIOB->ODR = 0x4080U;
    exercise("aht20_hw", reading, RT_EOK, 1, 1, 2, 0);
}

static void test_usage_never_uses_bus(void)
{
    exercise("aht20_hw extra", "Usage: aht20_hw\n", -RT_EINVAL, 0, 0, 0, 0);
}

static void test_rejects_bad_crc(void)
{
    HW_MODE = 1;
    exercise("aht20_hw", "aht20_hw: CRC mismatch\n", -RT_ERROR, 1, 1, 2, 0);
}

static void test_busy_is_bounded_without_retrigger(void)
{
    HW_MODE = 2;
    exercise("aht20_hw", "aht20_hw: measurement timeout\n", -RT_ERROR, 1, 1, 5, 0);
}

static void test_rejects_uncalibrated(void)
{
    HW_MODE = 3;
    exercise("aht20_hw", "aht20_hw: sensor not calibrated\n", -RT_ERROR, 0, 1, 0, 0);
}

static void test_unplugged_sensor_times_out_in_stock_renode(void)
{
    HW_MODE = 4;
    exercise("aht20_hw", "aht20_hw: I2C1 timeout\n", -RT_ERROR, 0, 0, 0, 0);
}

static void test_held_scl_does_not_put_a_trigger_on_bus(void)
{
    GPIO_MODE = 3;
    exercise("aht20_hw", "aht20_hw: I2C bus held low\n", -RT_ERROR, 0, 0, 0, 0);
}

static void test_legacy_gpio_command_still_works(void)
{
    exercise("aht20", reading, RT_EOK, 0, 0, 0, 1);
}

static int aht20_hw_unity(int argc, char **argv)
{
    (void)argv;
    if (argc != 1 || HW_ID != 0x41485448U)
        return -RT_EINVAL;
    UNITY_BEGIN();
    RUN_TEST(test_single_hardware_sample);
    RUN_TEST(test_preregistered_gpio_is_restored);
    RUN_TEST(test_usage_never_uses_bus);
    RUN_TEST(test_rejects_bad_crc);
    RUN_TEST(test_busy_is_bounded_without_retrigger);
    RUN_TEST(test_rejects_uncalibrated);
    RUN_TEST(test_unplugged_sensor_times_out_in_stock_renode);
    RUN_TEST(test_held_scl_does_not_put_a_trigger_on_bus);
    RUN_TEST(test_legacy_gpio_command_still_works);
    return UNITY_END() ? -RT_ERROR : RT_EOK;
}
MSH_CMD_EXPORT(aht20_hw_unity, Run hardware AHT20 Unity tests in Renode only);
