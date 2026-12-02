#!/usr/bin/env python3
"""Compile and run the Blue Pill PSK store against host Flash fakes only."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=os.environ.get('CC', 'gcc'))
    args = parser.parse_args()
    tests = Path(__file__).resolve().parent
    store = (tests.parents[1] / 'workspace/rt-thread-temp/bsp/stm32/'
             'stm32f103-blue-pill/applications/ble_auth')
    with tempfile.TemporaryDirectory(prefix='bluepill-psk-test-') as tmp:
        for name in ('store_test', 'store_faults'):
            exe = Path(tmp) / (name + ('.exe' if os.name == 'nt' else ''))
            subprocess.run([
                args.cc, '-std=c99', '-Wall', '-Wextra', '-Wshadow', '-Werror',
                '-pedantic', '-O2', '-I', str(store), str(store / 'key_store.c'),
                str(tests / (name + '.c')), '-o', str(exe),
            ], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    main()
