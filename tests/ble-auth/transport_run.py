#!/usr/bin/env python3
"""Compile the real DX32 driver against the host UART/GPIO boundary fake."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=os.environ.get('CC', 'gcc'))
    parser.add_argument('--active-low', action='store_true')
    args = parser.parse_args()
    tests = Path(__file__).resolve().parent
    board = (tests.parents[1] / 'workspace/rt-thread-temp/bsp/stm32/'
             'stm32f103-blue-pill/board')
    with tempfile.TemporaryDirectory(dir=tests, prefix='.transport-') as tmp:
        shim = Path(tmp)
        for name in ('rtthread', 'rtdevice', 'rthw', 'board', 'drv_gpio'):
            (shim / f'{name}.h').write_text('#include "transport_fake.h"\n', encoding='ascii')
        exe = shim / ('transport_test.exe' if os.name == 'nt' else 'transport_test')
        env = dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp)
        subprocess.run([
            args.cc, '-std=c99', '-Wall', '-Wextra', '-Wshadow', '-Werror', '-pedantic', '-O2',
            *(['-DBSP_DX32_LINK_ACTIVE_LOW'] if args.active_low else []),
            '-I', str(shim), '-I', str(tests), '-I', str(board),
            str(tests / 'transport_test.c'), str(board / 'dx32_ble.c'), '-o', str(exe),
        ], check=True, env=env)
        subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    main()
