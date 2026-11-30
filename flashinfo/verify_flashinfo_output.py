"""Run the board command as native C; only MMIO and rt_kprintf are fixtures."""

import argparse
import subprocess
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('--scratch', type=Path, required=True)
    parser.add_argument('--cc', default='gcc')
    args = parser.parse_args()

    headers = {
        'rtthread.h': '#define RT_EOK 0\n#define RT_ERROR 1\nint rt_kprintf(const char *, ...);\n',
        'finsh.h': '#define MSH_CMD_EXPORT(command, desc) int (*msh_entry)(int, char **) = command\n',
        'stm32f1xx.h': '#include <stdint.h>\nextern uint16_t flash_size_register;\n'
                       '#define FLASHSIZE_BASE (&flash_size_register)\n#define FLASH_BASE 0x08000000UL\n',
    }
    harness = r'''
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint16_t flash_size_register;
extern int (*msh_entry)(int, char **);

int rt_kprintf(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int result = vprintf(fmt, ap);
    va_end(ap);
    return result;
}

int main(int argc, char **argv)
{
    if (argc != 2)
        return 2;
    flash_size_register = (uint16_t)strtoul(argv[1], NULL, 10);
    return msh_entry(1, argv) == 0 ? 0 : 1;
}
'''
    with tempfile.TemporaryDirectory(dir=args.scratch) as work:
        work = Path(work)
        for filename, content in headers.items():
            (work / filename).write_text(content, encoding='ascii')
        fixture = work / 'fixture.c'
        fixture.write_text(harness, encoding='ascii')
        exe = work / 'verify.exe'
        subprocess.run([args.cc, '-std=c99', '-Wall', '-Wextra', '-Werror', '-I', work,
                        args.source.resolve(), fixture, '-o', exe], check=True)
        cases = (
            (64, 0, 'Flash total: 64 KiB\nFlash base:  0x08000000\nFlash end:   0x0800FFFF\n'),
            (128, 0, 'Flash total: 128 KiB\nFlash base:  0x08000000\nFlash end:   0x0801FFFF\n'),
            (0, 1, 'flashinfo: invalid flash size register (0x0000)\n'),
            (65535, 1, 'flashinfo: invalid flash size register (0xFFFF)\n'),
        )
        for size, status, output in cases:
            result = subprocess.run([exe, str(size)], capture_output=True, text=True)
            if (result.returncode, result.stdout, result.stderr) != (status, output, ''):
                raise SystemExit(f'Unexpected output/status for {size} KiB register value: {result}')
    print('PASS: 4 native command output cases (64 KiB, 128 KiB, 0x0000, 0xFFFF)')


if __name__ == '__main__':
    main()
