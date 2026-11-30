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
    parser.add_argument('--flash-kib', type=int, choices=(64, 128), default=64)
    args = parser.parse_args()
    nm = args.toolchain / 'arm-none-eabi-nm.exe'
    before = symbols(nm, args.baseline)
    after = symbols(nm, args.elf)
    expected = commands(before) | {'flashinfo'}
    actual = commands(after)
    if actual != expected:
        raise SystemExit(f'MSH commands: missing={expected - actual}, extra={actual - expected}')
    if 'flashinfo' not in after:
        raise SystemExit('Missing flashinfo function in ELF')
    for name in ('__bss_end', 'st_cdc_rx_queue', 'st_cdc_tx_queue'):
        if name not in before or name not in after or before[name] != after[name]:
            raise SystemExit(f'SRAM symbol missing or address changed: {name}')

    image = args.binary.read_bytes()
    if not 8 <= len(image) <= args.flash_kib * 1024:
        raise SystemExit(f'Invalid image length {len(image)} for {args.flash_kib} KiB Flash')
    stack, reset = struct.unpack_from('<II', image)
    if not (0x20000000 < stack <= 0x20005000 and stack % 8 == 0):
        raise SystemExit(f'Invalid initial stack pointer: {stack:#x}')
    if 'Reset_Handler' not in after or reset != (after['Reset_Handler'] | 1):
        raise SystemExit(f'Reset vector does not point to Reset_Handler: {reset:#x}')
    with tempfile.TemporaryDirectory(dir=args.scratch) as work:
        extracted = Path(work) / 'linked-image.bin'
        subprocess.run([args.toolchain / 'arm-none-eabi-objcopy.exe', '-O', 'binary',
                        args.elf, extracted], check=True)
        if extracted.read_bytes() != image:
            raise SystemExit('BIN does not match ELF load image')
    print(f'PASS: {len(image)} bytes; MSH: {", ".join(sorted(expected))}; '
          'BIN matches ELF, reset vector valid, three monitored SRAM addresses unchanged')


if __name__ == '__main__':
    main()
