#include <stdbool.h>
#include <stdint.h>
#include <rtthread.h>
#include <rthw.h>
#include <stm32f1xx_hal.h>
#include <finsh.h>
#include <msh.h>
#include <unity.h>

/* Only the Renode test ELF uses the virtual sensor's test-control registers. */
#define SENSOR_MODE       (*(volatile uint32_t *)0x60000000UL)
#define SENSOR_COUNT      (*(volatile const uint32_t *)0x60000004UL)
#define SENSOR_MODEL_ID   (*(volatile const uint32_t *)0x6000000CUL)
#define EXPECTED_MODEL_ID 0x00414854U

enum sensor_mode
{
    SENSOR_NORMAL = 0,
    SENSOR_NO_ACK = 1,
    SENSOR_BAD_CRC = 2,
    SENSOR_SCL_LOW = 3,
    SENSOR_BUSY = 4,
    SENSOR_NOT_CALIBRATED = 5,
};

static bool record_output;
static char output[256];
static rt_size_t output_pos;
static const char reading[] = "Temperature: 22.64 C, Humidity: 24.51 %RH\n";

bool __real_bluepill_st_cdc_console_output(const char *str);

/* Observe original formatted output and still send it via the real console. */
bool __wrap_bluepill_st_cdc_console_output(const char *str)
{
    if (record_output)
    {
        const char *p = str;
        while (*p != '\0' && output_pos < sizeof(output) - 1)
            output[output_pos++] = *p++;
        output[output_pos] = '\0';
    }
    return __real_bluepill_st_cdc_console_output(str);
}

void renode_unity_putc(char c)
{
    char text[] = {c, '\0'};
    rt_hw_console_output(text);
}

struct gpio_state
{
    uint32_t clock;
    uint32_t modes;
    uint32_t latch;
};

static struct gpio_state snapshot_gpio(void)
{
    struct gpio_state state;
    state.clock = RCC->APB2ENR & RCC_APB2ENR_IOPBEN;
    __HAL_RCC_GPIOB_CLK_ENABLE();
    state.modes = GPIOB->CRL;
    state.latch = GPIOB->ODR;
    if (!state.clock)
        __HAL_RCC_GPIOB_CLK_DISABLE();
    return state;
}

static void exercise(const char *line, const char *message, int status, uint32_t triggers)
{
    char cmd[32];
    const rt_size_t n = rt_strlen(line);
    const struct gpio_state before = snapshot_gpio();
    const uint32_t count_before = SENSOR_COUNT;
    int result;
    struct gpio_state after;

    TEST_ASSERT_TRUE(n < sizeof(cmd));
    rt_memcpy(cmd, line, n + 1);
    output_pos = 0;
    output[0] = '\0';
    record_output = true;
    result = msh_exec(cmd, n);
    record_output = false;
    after = snapshot_gpio();

    TEST_ASSERT_EQUAL_INT(status, result);
    TEST_ASSERT_EQUAL_UINT32(triggers, SENSOR_COUNT - count_before);
    TEST_ASSERT_EQUAL_HEX32(before.clock, after.clock);
    TEST_ASSERT_EQUAL_HEX32(before.modes, after.modes);
    TEST_ASSERT_EQUAL_HEX32(before.latch, after.latch);
    if (status == RT_EOK)
        TEST_ASSERT_EQUAL_STRING(message, output);
    else
    {
        TEST_ASSERT_TRUE(rt_strstr(output, message) != RT_NULL);
        TEST_ASSERT_TRUE(rt_strstr(output, "Temperature:") == RT_NULL);
    }
}

void setUp(void)
{
    record_output = false;
    SENSOR_MODE = SENSOR_NORMAL;
}

void tearDown(void)
{
    SENSOR_MODE = SENSOR_NORMAL;
}

static void test_one_fresh_sample(void)
{
    exercise("aht20", reading, RT_EOK, 1);
}

static void test_reject_arguments_before_trigger(void)
{
    exercise("aht20 extra", "Usage: aht20\n", -RT_EINVAL, 0);
}

static void test_nack_without_trigger(void)
{
    SENSOR_MODE = SENSOR_NO_ACK;
    exercise("aht20", "aht20: no ACK at 0x38\n", -RT_ERROR, 0);
}

static void test_crc_failure_is_not_reported_as_reading(void)
{
    SENSOR_MODE = SENSOR_BAD_CRC;
    exercise("aht20", "aht20: CRC mismatch\n", -RT_ERROR, 1);
}

static void test_low_scl_times_out_without_trigger(void)
{
    SENSOR_MODE = SENSOR_SCL_LOW;
    exercise("aht20", "aht20: I2C bus held low\n", -RT_ERROR, 0);
}

static void test_busy_timeout_does_not_retrigger(void)
{
    SENSOR_MODE = SENSOR_BUSY;
    exercise("aht20", "aht20: measurement timeout\n", -RT_ERROR, 1);
}

static void test_uncalibrated_sensor_is_not_triggered(void)
{
    SENSOR_MODE = SENSOR_NOT_CALIBRATED;
    exercise("aht20", "aht20: sensor not calibrated\n", -RT_ERROR, 0);
}

static int aht20_unity(int argc, char **argv)
{
    (void)argv;
    if (argc != 1)
        return -RT_EINVAL;
    if (SENSOR_MODEL_ID != EXPECTED_MODEL_ID)
    {
        rt_kprintf("aht20_unity: Renode AHT20 model not attached\n");
        return -RT_ERROR;
    }
    UNITY_BEGIN();
    RUN_TEST(test_one_fresh_sample);
    RUN_TEST(test_reject_arguments_before_trigger);
    RUN_TEST(test_nack_without_trigger);
    RUN_TEST(test_crc_failure_is_not_reported_as_reading);
    RUN_TEST(test_low_scl_times_out_without_trigger);
    RUN_TEST(test_busy_timeout_does_not_retrigger);
    RUN_TEST(test_uncalibrated_sensor_is_not_triggered);
    return UNITY_END() == 0 ? RT_EOK : -RT_ERROR;
}
MSH_CMD_EXPORT(aht20_unity, Run AHT20 Unity tests in Renode only);
