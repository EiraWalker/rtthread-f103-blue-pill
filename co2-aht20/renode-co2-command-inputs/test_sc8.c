#include <stdbool.h>
#include <stdint.h>
#include <rtthread.h>
#include <rthw.h>
#include <finsh.h>
#include <msh.h>
#include <unity.h>

/* Only this test ELF uses the virtual peer's out-of-band control. It runs the real MSH. */
#define SC8_MODE    (*(volatile uint32_t *)0x60000020UL)
#define SC8_COUNT   (*(volatile const uint32_t *)0x60000024UL)
#define SC8_BYTES   (*(volatile const uint32_t *)0x60000028UL)
#define SC8_BAD     (*(volatile const uint32_t *)0x6000002CUL)
#define SC8_ID      (*(volatile const uint32_t *)0x60000030UL)
#define SC8_REPLY   (*(volatile const uint32_t *)0x60000034UL)
#define EXPECTED_SC8_ID 0x00534338U

enum sc8_mode
{
    SAMPLE = 0, OUTSIDE, CORRUPT, SILENT, ACTIVE_THEN_SAMPLE, ACTIVE_ONLY, TRUNCATED = 7,
};

static bool recording;
static char output[160];
static rt_size_t output_pos;
static const char reading[] = "CO2: 522 ppm\n";
static const char timeout[] = "co2: response timeout\n";

bool __real_bluepill_st_cdc_console_output(const char *str);
bool __wrap_bluepill_st_cdc_console_output(const char *str)
{
    if (recording)
    {
        const char *p = str;
        while (*p && output_pos < sizeof(output) - 1)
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

static void exercise(const char *cmd, const char *message, bool success, uint32_t requests, uint32_t reply_bytes)
{
    char line[24];
    const rt_size_t n = rt_strlen(cmd);
    const uint32_t req_before = SC8_COUNT;
    const uint32_t tx_before = SC8_BYTES;
    const uint32_t rx_before = SC8_REPLY;
    const uint32_t bad_before = SC8_BAD;
    int status;
    TEST_ASSERT_TRUE(n < sizeof(line));
    rt_memcpy(line, cmd, n + 1);
    output_pos = 0;
    output[0] = '\0';
    recording = true;
    status = msh_exec(line, n);
    recording = false;
    if (success)
    {
        TEST_ASSERT_EQUAL_INT(RT_EOK, status);
        TEST_ASSERT_EQUAL_STRING(message, output);
    }
    else
    {
        char expected[sizeof(output)];
        TEST_ASSERT_TRUE(status < RT_EOK);
        rt_snprintf(expected, sizeof(expected), "%sco2: command failed %d.\n", message, status);
        TEST_ASSERT_EQUAL_STRING(expected, output);
    }
    TEST_ASSERT_EQUAL_UINT32(requests, SC8_COUNT - req_before);
    TEST_ASSERT_EQUAL_UINT32(requests * 5U, SC8_BYTES - tx_before);
    TEST_ASSERT_EQUAL_UINT32(reply_bytes, SC8_REPLY - rx_before);
    TEST_ASSERT_EQUAL_UINT32(0U, SC8_BAD - bad_before);
}

void setUp(void)
{
    SC8_MODE = SAMPLE;
    recording = false;
}

void tearDown(void)
{
    SC8_MODE = SAMPLE;
}

static void test_query_datasheet_reply(void)
{
    exercise("co2", reading, true, 1, 14);
}

static void test_usage_sends_nothing(void)
{
    exercise("co2 extra", "Usage: co2\n", false, 0, 0);
}

static void test_6000_is_success_with_warning(void)
{
    SC8_MODE = OUTSIDE;
    exercise("co2", "CO2: 6000 ppm (outside 400-5000 ppm spec)\n", true, 1, 14);
}

static void test_bad_crc_is_error(void)
{
    SC8_MODE = CORRUPT;
    exercise("co2", "co2: bad reply CRC\n", false, 1, 14);
}

static void test_no_reply_is_timeout(void)
{
    SC8_MODE = SILENT;
    exercise("co2", timeout, false, 1, 0);
}

static void test_partial_reply_is_timeout(void)
{
    SC8_MODE = TRUNCATED;
    exercise("co2", timeout, false, 1, 6);
}

static void test_active_frame_alone_is_not_a_query_reply(void)
{
    SC8_MODE = ACTIVE_ONLY;
    exercise("co2", timeout, false, 1, 16);
}

static void test_active_frame_before_query_reply_is_ignored(void)
{
    SC8_MODE = ACTIVE_THEN_SAMPLE;
    exercise("co2", reading, true, 1, 30);
}

static void test_repeat_requests_once_each(void)
{
    exercise("co2", reading, true, 1, 14);
    exercise("co2", reading, true, 1, 14);
}

static int sc8_unity(int argc, char **argv)
{
    (void)argv;
    if (argc != 1 || SC8_ID != EXPECTED_SC8_ID)
    {
        rt_kprintf("sc8_unity: requires Renode SC8 peer\n");
        return -RT_ERROR;
    }
    UNITY_BEGIN();
    RUN_TEST(test_query_datasheet_reply);
    RUN_TEST(test_usage_sends_nothing);
    RUN_TEST(test_6000_is_success_with_warning);
    RUN_TEST(test_bad_crc_is_error);
    RUN_TEST(test_no_reply_is_timeout);
    RUN_TEST(test_partial_reply_is_timeout);
    RUN_TEST(test_active_frame_alone_is_not_a_query_reply);
    RUN_TEST(test_active_frame_before_query_reply_is_ignored);
    RUN_TEST(test_repeat_requests_once_each);
    return UNITY_END() == 0 ? RT_EOK : -RT_ERROR;
}
MSH_CMD_EXPORT(sc8_unity, Run SC8 Unity tests in Renode only);
