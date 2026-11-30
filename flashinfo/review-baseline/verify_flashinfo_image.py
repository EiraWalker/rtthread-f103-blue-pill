import argparse
import re
import struct
import subprocess
import tempfile
from pathlib import Path


def symbols(nm, elf):
    output = subprocess.check_output([nm, '--defined-only', str(elf)], text=True)
    return {name: int(address, 16) for address, name in
            re.findall(r'^([0-9a-f]+) [A-Za-z] (\S+)$', output, re.M)}


def commands(names):
    return {name[7:] for name in names if name.startswith('__fsym_')
            and not name.endswith(('_name', '_desc'))}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('elf', type=Path)
    parser.add_argument('binary', type=Path)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('--toolchain', type=Path, required=True)
    parser.add_argument('--scratch', type=Path, required=True)
    args = parser.parse_args()
    nm = args.toolchain / 'arm-none-eabi-nm.exe'
    before = symbols(nm, args.baseline)
    after = symbols(nm, args.elf)
    expected = commands(before) | {'flashinfo'}
    assert commands(after) == expected, (f'MSH commands: missing={expected - commands(after)}, '
                                         f'extra={commands(after) - expected}')
    assert 'flashinfo' in after
    for name in ('__bss_end', 'st_cdc_rx_queue', 'st_cdc_tx_queue'):
        assert before[name] == after[name], f'SRAM address changed: {name}'

    image = args.binary.read_bytes()
    assert 0 < len(image) <= 64 * 1024, 'Image exceeds the firmware Flash region'
    stack, reset = struct.unpack_from('<II', image)
    assert 0x20000000 < stack <= 0x20005000 and stack % 8 == 0, hex(stack)
    assert reset == (after['Reset_Handler'] | 1), hex(reset)
    with tempfile.TemporaryDirectory(dir=args.scratch) as work:
        extracted = Path(work) / 'linked-image.bin'
        subprocess.run([args.toolchain / 'arm-none-eabi-objcopy.exe', '-O', 'binary',
                        args.elf, extracted], check=True)
        assert extracted.read_bytes() == image, 'BIN does not match ELF load image'
    print(f'PASS: {len(image)} bytes; MSH: {", ".join(sorted(expected))}; '
          'BIN matches ELF, reset vector valid, SRAM layout unchanged')


if __name__ == '__main__':
    main()
