"""Verify and freeze the combined Blue Pill release image; never write a board."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

OPS = Path(__file__).absolute().parents[1]
WORK = OPS / 'workspace'
BSP = WORK / 'rt-thread-temp/bsp/stm32/stm32f103-blue-pill'
TOOLS = WORK / 'toolchain/bin'
ARCHIVE = OPS / 'archive'
FROZEN = ARCHIVE / 'sc8-aht20'
SCRATCH = Path('E:/AI-Agent/Hermes/cache/scratch')
BASENAME = 'rtthread-blue-pill-st-cdc-sc8-aht20'
AHT20_SOFTWARE_SHA256 = '786a2821868c33ad6ed15fecc98526b725888568767de739a0e1d6032d8c6a12'
BASE_ELF = OPS / 'archive/aht20-one-shot/rtthread-nano-msh-stm32f103c8-st-cdc-aht20-once.elf'


def tool(name, *args):
    return subprocess.check_output([str(TOOLS / f'arm-none-eabi-{name}.exe'), *map(str, args)], text=True)


def symbols(elf):
    return {name: int(addr, 16) for addr, name in re.findall(
        r'^([0-9a-f]+) [A-Za-z] (\S+)$', tool('nm', '--defined-only', elf), re.M)}


def exports(sym):
    return {n[7:] for n in sym if n.startswith('__fsym_') and not n.endswith(('_name', '_desc'))}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='fresh directory outside archive/ (default: under tests/out/)')
    args = parser.parse_args()
    out = args.out.resolve() if args.out else None
    if out is not None and (out.is_relative_to(ARCHIVE) or out.exists()):
        parser.error('--out must be a fresh directory outside archive/')
    elf, binary = BSP / 'rt-thread.elf', BSP / 'rtthread.bin'
    apps = BSP / 'applications'
    sources = [apps / 'aht20_once.c', apps / 'sc8_co2_once.c',
               apps / 'aht20_hw/aht20_hw.c', apps / 'aht20_hw/SConscript',
               BSP / 'packages/stm32f1_hal_driver-latest/Src/stm32f1xx_hal_i2c.c']
    assert digest(sources[0]) == AHT20_SOFTWARE_SHA256, 'original software-I2C command changed'
    old, new = symbols(BASE_ELF), symbols(elf)
    assert exports(new) == exports(old) | {'sc8', 'aht20_hw'}, sorted(exports(new))
    for symbol in ('HAL_I2C_Init', 'HAL_I2C_Master_Transmit', 'HAL_I2C_Master_Receive',
                   'aht20', 'aht20_hw', 'sc8', 'msh_exec', 'finsh_system_init', 'bluepill_st_cdc_console_output'):
        assert 0x08000000 <= new[symbol] < 0x08010000, symbol
    for symbol in ('_sbss', '__bss_end', 'st_cdc_rx_queue', 'st_cdc_tx_queue'):
        assert new[symbol] == old[symbol], symbol
    raw = binary.read_bytes()
    sp, reset = struct.unpack_from('<II', raw)
    assert 0x20000000 < sp <= 0x20005000 and sp % 8 == 0
    assert reset == (new['Reset_Handler'] | 1) and len(raw) <= 65536
    with tempfile.TemporaryDirectory(prefix='blue-pill-combined-', dir=SCRATCH) as tmp:
        derived = Path(tmp) / 'from-elf.bin'
        tool('objcopy', '-O', 'binary', elf, derived)
        assert derived.read_bytes() == raw, 'ELF/BIN load image differs'
    files = {f'{BASENAME}.elf': elf, f'{BASENAME}.bin': binary}
    for name, src in files.items():
        assert (FROZEN / name).read_bytes() == src.read_bytes(), f'build differs from frozen {name}'
    if out is None:
        base = OPS / 'tests/out'
        base.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix='sc8-image-', dir=base))
    else:
        out.mkdir(parents=True, exist_ok=False)
    frozen = {}
    for name, source in files.items():
        dest = out / name
        shutil.copyfile(source, dest)
        assert dest.read_bytes() == source.read_bytes()
        frozen[dest.suffix[1:]] = {'file': dest.name, 'sha256': digest(dest)}
    receipt = {'artifacts': frozen, 'bin_size': len(raw), 'reset_vector': f'{reset:#010x}',
               'msh_commands': sorted(exports(new)), 'static_sram_unchanged': True,
               'original_aht20_source_unchanged': True,
               'input_sha256': {p.relative_to(BSP).as_posix(): digest(p) for p in sources},
               'verification': 'build/image only'}
    report = out / 'image-verification.json'
    report.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(receipt, indent=2))
    print(report)


if __name__ == '__main__':
    main()
