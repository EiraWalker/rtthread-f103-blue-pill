"""Verify and freeze the Blue Pill AHT20 candidate, without touching the board."""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / 'workspace'
BSP = WORKSPACE / 'rt-thread-temp/bsp/stm32/stm32f103-blue-pill'
TOOLS = WORKSPACE / 'toolchain/bin'
BASE = ROOT / 'archive/flashinfo-128k/rtthread-nano-msh-stm32f103c8-st-cdc-flashinfo-128k.elf'
ARCHIVE = ROOT / 'archive'
FROZEN = ARCHIVE / 'aht20-one-shot'
NAME = 'rtthread-nano-msh-stm32f103c8-st-cdc-aht20-once'


def command(tool, *args):
    return subprocess.check_output([str(TOOLS / f'arm-none-eabi-{tool}.exe'), *map(str, args)], text=True)


def symbols(elf):
    return {name: int(addr, 16) for addr, name in re.findall(
        r'^([0-9a-f]+) [A-Za-z] (\S+)$', command('nm', '--defined-only', elf), re.M)}


def exports(sym):
    return {name[7:] for name in sym if name.startswith('__fsym_') and not name.endswith(('_name', '_desc'))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='fresh directory outside archive/ (default: under tests/out/)')
    args = parser.parse_args()
    out = args.out.resolve() if args.out else None
    if out is not None and (out.is_relative_to(ARCHIVE) or out.exists()):
        parser.error('--out must be a fresh directory outside archive/')
    baseline = symbols(BASE)
    elf = BSP / 'rt-thread.elf'
    binary = BSP / 'rtthread.bin'
    actual = symbols(elf)
    assert 'aht20' not in exports(baseline), 'wrong baseline'
    assert exports(actual) == exports(baseline) | {'aht20'}, exports(actual)
    for name in ('_sbss', '__bss_end', 'st_cdc_rx_queue', 'st_cdc_tx_queue', 'st_cdc_worker_stack'):
        assert actual[name] == baseline[name], name
    for name in ('aht20', 'bluepill_st_cdc_console_output', 'finsh_system_init', 'msh_exec', 'rt_hw_us_delay'):
        assert 0x08000000 <= actual[name] < 0x08010000, name
    image = binary.read_bytes()
    sp, reset = struct.unpack_from('<II', image)
    assert 0 < len(image) <= 64 * 1024, len(image)
    assert 0x20000000 < sp <= 0x20005000 and sp % 8 == 0, hex(sp)
    assert reset == (actual['Reset_Handler'] | 1), hex(reset)
    with tempfile.TemporaryDirectory(prefix='aht20-image-', dir=Path('E:/AI-Agent/Hermes/cache/scratch')) as tmp:
        raw = Path(tmp) / 'objcopy.bin'
        command('objcopy', '-O', 'binary', elf, raw)
        assert raw.read_bytes() == image, 'BIN differs from ELF load image'
    report = (f'PASS: image {len(image)} bytes; SHA-256 {sha256(image).hexdigest()}\n'
              f'PASS: MSH {", ".join(sorted(exports(actual)))}\n'
              f'PASS: ELF matches BIN; reset vector {reset:#010x}; unchanged static SRAM layout\n')
    files = {f'{NAME}.elf': elf, f'{NAME}.bin': binary}
    for name, src in files.items():
        assert (FROZEN / name).read_bytes() == src.read_bytes(), f'build differs from frozen {name}'
    if out is None:
        base = ROOT / 'tests/out'
        base.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix='aht20-image-', dir=base))
    else:
        out.mkdir(parents=True, exist_ok=False)
    for name, src in files.items():
        dst = out / name
        shutil.copyfile(src, dst)
        assert dst.read_bytes() == src.read_bytes(), dst
    (out / 'image-verification.log').write_text(report, encoding='utf-8')
    print(report, end='')
    print(out / f'{NAME}.bin')


if __name__ == '__main__':
    main()
