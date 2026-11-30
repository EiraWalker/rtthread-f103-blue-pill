"""Exercise the real aht20 MSH function against a host-mode GPIO/I2C fixture."""
import argparse
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'workspace/rt-thread-temp/bsp/stm32/stm32f103-blue-pill/applications/aht20_once.c'
SCRATCH = ROOT.parents[1] / 'cache/scratch'
HEADERS = {
    'rtthread.h': '''#include <stddef.h>
#define RT_NULL NULL
#define RT_EOK 0
#define RT_ERROR 1
#define RT_ETIMEOUT 2
#define RT_EBUSY 7
#define RT_EIO 8
#define RT_EINVAL 10
unsigned rt_tick_get(void);
unsigned rt_tick_from_millisecond(int ms);
void rt_thread_mdelay(int ms);
void rt_kprintf(const char *format, ...);
''',
    'rthw.h': 'void rt_hw_us_delay(unsigned us);\n',
    'finsh.h': '#define MSH_CMD_EXPORT(name, desc) int run_msh(int n) { return name(n, 0); }\n',
    'stm32f1xx_hal.h': '''#include <stdint.h>
typedef struct { uint32_t CRL, ODR; } GPIO_TypeDef;
extern GPIO_TypeDef port;
extern struct clocks { uint32_t APB1ENR, APB2ENR; } clocks;
#define GPIOB (&port)
#define RCC (&clocks)
#define GPIO_PIN_6 (1u << 6)
#define GPIO_PIN_7 (1u << 7)
#define RCC_APB1ENR_I2C1EN (1u << 21)
#define RCC_APB2ENR_IOPBEN (1u << 3)
#define __HAL_RCC_GPIOB_CLK_ENABLE() (RCC->APB2ENR |= RCC_APB2ENR_IOPBEN)
#define __HAL_RCC_GPIOB_CLK_DISABLE() (RCC->APB2ENR &= ~RCC_APB2ENR_IOPBEN)
typedef enum { GPIO_PIN_RESET, GPIO_PIN_SET } GPIO_PinState;
void HAL_GPIO_WritePin(GPIO_TypeDef *gpio, uint16_t pins, GPIO_PinState state);
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *gpio, uint16_t pin);
''',
}
FIXTURE = r'''
#include <assert.h>
#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "stm32f1xx_hal.h"

int run_msh(int argc);
GPIO_TypeDef port;
struct clocks clocks;
#define SCL GPIO_PIN_6
#define SDA GPIO_PIN_7
#define BASE_CRL 0x44484444u
#define BASE_ODR 0x0050u
#define BASE_RCC 0x4015u

enum { OK, CRC, NACK, SCL_STUCK, NOT_READY, BUSY, USAGE, RETRY, PIN_OWNER, MID_SCL_STUCK };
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

void HAL_GPIO_WritePin(GPIO_TypeDef *gpio, uint16_t pins, GPIO_PinState state)
{
    int old_scl = level(SCL), old_sda = level(SDA);
    assert(gpio == GPIOB && (clocks.APB2ENR & RCC_APB2ENR_IOPBEN));
    assert(!(pins & ~(SCL | SDA)));
    if (state == GPIO_PIN_SET) gpio->ODR |= pins; else gpio->ODR &= ~pins;
    if ((gpio->CRL >> 24) != 0x66u || scenario == SCL_STUCK) return;
    if (old_scl && !level(SCL))
    {
        falling_pending = 1;
        falling_us = us;
    }
    if (active && !level(SCL) && old_sda != level(SDA))
        assert(!falling_pending && us - falling_us >= 5);
    if (mid_fault)
    {
        if (!old_scl && level(SCL)) stop_attempted = 1;
        return;
    }
    if (old_scl && level(SCL) && old_sda != level(SDA))
    {
        if (!level(SDA))
        {
            assert(!active);
            active = 1;
            pulses = 0;
            read_len = transaction == 0 ? 1 : transaction == 1 ? 0 : 7;
            clocks_expected = scenario == NACK ? 9 : read_len ? 9 * (1 + read_len) : 36;
            if (read_len == 7) assert(ms - trigger_end_ms >= 80);
        }
        else
        {
            assert(active && pulses == clocks_expected + 1);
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
    if (pulses == clocks_expected + 1) { assert(!level(SDA)); return; }
    assert(pulses <= clocks_expected);
    if (byte == 0 || !read_len)
    {
        unsigned sent = read_len ? 0x71 : trigger[byte];
        assert(level(SDA) == (bit == 8 ? 1 : expect_data_bit(sent, bit)));
    }
    else
    {
        /* Acknowledge all received bytes except the last one. */
        assert(level(SDA) == (bit < 8 || (int)byte == read_len));
    }
}

GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *gpio, uint16_t pin)
{
    assert(gpio == GPIOB && (clocks.APB2ENR & RCC_APB2ENR_IOPBEN));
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

unsigned rt_tick_get(void) { return ms; }
unsigned rt_tick_from_millisecond(int delay) { return (unsigned)delay; }
void rt_thread_mdelay(int delay) { ms += (unsigned)delay; }
void rt_hw_us_delay(unsigned delay) { us += delay; }
void rt_kprintf(const char *fmt, ...)
{
    va_list ap;
    assert(output[0] == 0); /* One result line, even after polling. */
    va_start(ap, fmt);
    vsnprintf(output, sizeof(output), fmt, ap);
    va_end(ap);
}

static void test(int which, const char *text, int transactions, unsigned triggers,
                 unsigned initial_tick, unsigned initial_rcc)
{
    scenario = which;
    clocks.APB1ENR = 0x10800000;
    clocks.APB2ENR = initial_rcc;
    port.CRL = which == PIN_OWNER ? (BASE_CRL ^ (1u << 24)) : BASE_CRL;
    unsigned initial_crl = port.CRL;
    port.ODR = BASE_ODR;
    ms = initial_tick;
    us = trigger_count = 0;
    transaction = active = 0;
    falling_us = held_low_reads = 0;
    falling_pending = mid_fault = stop_attempted = 0;
    output[0] = 0;
    int result = run_msh(which == USAGE ? 2 : 1);
    assert((result == 0) == (which == OK || which == RETRY));
    assert(strcmp(text, output) == 0);
    assert(transaction == transactions && trigger_count == triggers);
    if (which == MID_SCL_STUCK)
        assert(active && mid_fault && stop_attempted && held_low_reads > 40 && held_low_reads <= 80);
    else
        assert(!active);
    assert(port.CRL == initial_crl && port.ODR == BASE_ODR && clocks.APB2ENR == initial_rcc);
    if (which == SCL_STUCK) assert(us > 0 && us <= 250);
    if (which == BUSY) assert(ms - initial_tick < 125);
    if (initial_tick == 0) assert(ms >= 100);
    printf("PASS %s", text);
}

int main(void)
{
    const char *reading = "Temperature: 22.64 C, Humidity: 24.51 %RH\n";
    test(OK, reading, 3, 1, 1000, BASE_RCC);
    test(OK, reading, 3, 1, 0, BASE_RCC | RCC_APB2ENR_IOPBEN);
    test(RETRY, reading, 4, 1, 1000, BASE_RCC);
    test(CRC, "aht20: CRC mismatch\n", 3, 1, 1000, BASE_RCC);
    test(NACK, "aht20: no ACK at 0x38\n", 1, 0, 1000, BASE_RCC);
    test(SCL_STUCK, "aht20: I2C bus held low\n", 0, 0, 1000, BASE_RCC);
    test(MID_SCL_STUCK, "aht20: I2C bus held low\n", 0, 0, 1000, BASE_RCC);
    test(NOT_READY, "aht20: sensor not calibrated\n", 1, 0, 1000, BASE_RCC);
    test(BUSY, "aht20: measurement timeout\n", 7, 1, 1000, BASE_RCC);
    test(USAGE, "Usage: aht20\n", 0, 0, 1000, BASE_RCC);
    test(PIN_OWNER, "aht20: PB6/PB7 already configured\n", 0, 0, 1000, BASE_RCC);
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default='gcc')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='aht20-fixture-', dir=SCRATCH) as directory:
        root = Path(directory)
        for name, data in HEADERS.items():
            (root / name).write_text(data, encoding='ascii')
        fixture = root / 'fixture.c'
        fixture.write_text(FIXTURE, encoding='ascii')
        exe = root / 'fixture.exe'
        subprocess.run([args.cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-O2',
                        '-I', str(root), str(SOURCE), str(fixture), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == '__main__':
    main()
