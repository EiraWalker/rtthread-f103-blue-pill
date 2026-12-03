"""Verify/freeze the standard Blue Pill air ELF/BIN and source delta; never use SWD."""
from argparse import ArgumentParser
import difflib
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
from zipfile import ZipFile

from verify_sensor_image import BSP, OPS, digest, exports, symbols, tool

AIR = OPS / 'archive/air'
NAME = 'rtthread-blue-pill-air'
NANO_COMMIT = 'dc1b25035238a13b666fb0091b33684f2cb5a56e'
NANO_SHA = '8f75d4b1470855e832e7349ff01bd8dd885c99037ea2b2f00336b676562847fe'
RT_ROOT = OPS / 'workspace/rt-thread-temp'
BOARD = BSP.relative_to(RT_ROOT)
# BUILD.md provisions this ignored dependency separately; record hashes, not its source.
HASH_ONLY_PREFIX = (BOARD / 'packages/stm32cube_legacy_usb').as_posix() + '/'
SOURCE_DIRS = (*(BOARD / d for d in ('applications', 'board', 'st_usb_cdc', 'packages', 'CubeMX_Config')),
               *(Path(d) for d in ('bsp/stm32/libraries/HAL_Drivers', 'src', 'include', 'tools',
                                   'libcpu/arm/cortex-m3', 'libcpu/arm/common', 'components/finsh',
                                   'components/utilities')),
               *(Path('components/drivers') / d for d in ('core', 'include', 'i2c', 'pin', 'serial', 'ipc')))
SOURCE_SUFFIXES = {'.c', '.cpp', '.h', '.hpp', '.lds', '.s', '.py', '.inc', '.icf', '.sct'}
BUILD_NAMES = {'SConstruct', 'SConscript', 'Kconfig', '.config'}
ROOTS = {Path(d) for d in ('.', BOARD, 'components', 'components/drivers', 'libcpu', 'libcpu/arm')}
OLD_EXPORTS = {'air', 'clear', 'flashinfo', 'free', 'help', 'list', 'ps', 'reboot', 'temp', 'version'}
STANDARD_EXPORTS = {'console', 'pin', 'backtrace'}
REQUIRED_CONFIG = {'RT_USING_DEVICE', 'RT_USING_DEVICE_OPS', 'RT_USING_SERIAL', 'RT_USING_SERIAL_V1',
                   'RT_USING_I2C', 'RT_USING_I2C_BITOPS', 'RT_USING_SOFT_I2C', 'RT_USING_SOFT_I2C1',
                   'RT_USING_PIN', 'BSP_USING_UART1', 'BSP_USING_UART2'}
# Each symbol must resolve inside the matching object's allocated map range,
# not merely appear in the map's discarded sections or cross-reference table.
LINKED = {
    'src/components': ('entry',),
    'drivers/core/device': ('rt_device_register', 'rt_device_find', 'rt_device_open', 'rt_device_read', 'rt_device_write'),
    'drivers/drv_usart': ('rt_hw_usart_init', 'USART1_IRQHandler', 'USART2_IRQHandler'),
    'drivers/serial/dev_serial': ('rt_hw_serial_register', 'rt_hw_serial_isr', 'serial_ops'),
    'drivers/drv_gpio': ('rt_hw_pin_init',),
    'drivers/pin/dev_pin': ('rt_pin_read',),
    'drivers/i2c/dev_i2c_core': ('rt_i2c_transfer', 'rt_i2c_bus_device_register'),
    'drivers/i2c/dev_i2c_dev': ('i2c_ops',),
    'drivers/i2c/dev_i2c_bit_ops': ('rt_i2c_bit_add_bus',),
    'drivers/i2c/dev_soft_i2c': ('rt_soft_i2c_init',),
    'applications/commands/env_cmd': ('air',),
    'applications/environment/env_service': ('env_sample_once',),
    'applications/drivers/aht20': ('aht20_ops', 'aht20_device'),
    'applications/drivers/sc8': ('sc8_ops', 'sc8_device'),
    'finsh/msh': ('msh_exec',), 'finsh/cmd': ('list_device',),
    'board/console': ('rt_hw_console_getchar', 'rt_hw_console_output'),
    'st_usb_cdc/st_cdc_console': ('bluepill_st_cdc_console_output', 'bluepill_st_cdc_handoff_pending'),
    'CDC/Src/usbd_cdc': ('USBD_CDC_TransmitPacket',), 'Core/Src/usbd_core': ('USBD_Init',),
}
NOT_LINKED = {'rt_hw_console_init', 'aht20_hw', 'HAL_I2C_Init', 'HAL_I2C_Master_Receive', 'HAL_I2C_Master_Transmit',
              'rt_usbd_core_init', 'rt_usb_device_init', 'rt_usb_vcom_init', 'UnityBegin', 'UnityEnd'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def source_file(path):
    return path.suffix.lower() in SOURCE_SUFFIXES or path.name in BUILD_NAMES or path.name.startswith('Kconfig.')


def source_bytes(root):
    paths = {p for folder in SOURCE_DIRS for p in (root / folder).rglob('*') if p.is_file() and source_file(p)}
    paths.update(p for folder in ROOTS for p in (root / folder).iterdir() if p.is_file() and source_file(p))
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(paths)}


def nano_sources():
    prefix = RT_ROOT.relative_to(OPS).as_posix() + '/'
    args = ['git', '-C', str(OPS), 'archive', '--format=zip', NANO_COMMIT, '--', prefix.rstrip('/')]
    with ZipFile(BytesIO(subprocess.check_output(args, timeout=90))) as archive:
        result = {}
        for name in archive.namelist():
            if name.startswith(prefix) and not name.endswith('/'):
                path = Path(name[len(prefix):])
                if source_file(path) and (path.parent in ROOTS or any(path.is_relative_to(d) for d in SOURCE_DIRS)):
                    result[path.as_posix()] = archive.read(name)
        return result


def source_delta(before, after):
    changes, diff = {}, []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        changes[path] = {'before': sha256(old).hexdigest() if old is not None else None,
                         'after': sha256(new).hexdigest() if new is not None else None}
        if path.startswith(HASH_ONLY_PREFIX):
            continue
        # The receipt hashes exact input bytes; the human review diff uses LF.
        diff.extend(difflib.unified_diff(
            (old or b'').decode('utf-8', errors='backslashreplace').splitlines(),
            (new or b'').decode('utf-8', errors='backslashreplace').splitlines(),
            'a/' + path if old is not None else '/dev/null',
            'b/' + path if new is not None else '/dev/null', lineterm=''))
    return changes, ''.join(line + '\n' for line in diff)


def linked_image(elf):
    syms = symbols(elf)
    required = {name for names in LINKED.values() for name in names}
    require(required <= syms.keys(), f'Standard RT-Thread linked symbols missing: {sorted(required - syms.keys())}')
    require(not NOT_LINKED & syms.keys(), f'Legacy/unrequested symbols linked: {sorted(NOT_LINKED & syms.keys())}')
    commands = exports(syms)
    require(OLD_EXPORTS <= commands <= OLD_EXPORTS | STANDARD_EXPORTS, f'Unexpected release commands: {sorted(commands)}')
    for name in required:
        low, high = (0x20000000, 0x20005000) if name in {'aht20_device', 'sc8_device'} else (0x08000000, 0x08010000)
        require(low <= syms[name] < high, f'{name}: out of allocated C8 address range')
    require(0x20000000 < syms['__bss_end'] <= 0x20005000, 'Static SRAM exceeds Blue Pill range')
    return syms


def linked_owners(map_text, syms):
    ranges = []
    pattern = r'^\s+(?:\.\S+\s+)?0x([\da-f]+)\s+0x([\da-f]+)\s+(\S+\.o)(?:\s|$)'
    _, marker, allocated = map_text.partition('Linker script and memory map')
    require(marker, 'Missing allocated-sections marker in GNU linker map')
    for line in allocated.split('Cross Reference Table', 1)[0].splitlines():
        if match := re.search(pattern, line, re.I):
            start, size = (int(v, 16) for v in match.group(1, 2))
            ranges.append((start, start + size, match[3].replace('\\', '/')))
    owners = {}
    for expected, names in LINKED.items():
        for name in names:
            address = syms[name]
            candidates = {obj for start, end, obj in ranges if start <= address < end}
            matches = sorted(obj for obj in candidates if obj.endswith('/' + expected + '.o'))
            require(len(matches) == 1, f'{name}: 0x{address:08x} not in map object {expected}.o: {sorted(candidates)}')
            owners[name] = {'address': hex(address), 'object': matches[0]}
    return owners


def freeze(elf, binary, link_map, rt_root, out):
    require(not out.exists() and not out.is_relative_to(AIR), 'Use a fresh output directory outside archive/air/')
    baseline = subprocess.check_output(['git', '-C', str(OPS), 'show', f'{NANO_COMMIT}:air/{NAME}.elf'], timeout=15)
    require(sha256(baseline).hexdigest() == NANO_SHA, 'Frozen Nano baseline identity changed')
    elf_raw = elf.read_bytes()
    syms = linked_image(elf)
    raw, map_raw = binary.read_bytes(), link_map.read_bytes()
    owners = linked_owners(map_raw.decode('utf-8', errors='replace'), syms)
    require(8 <= len(raw) <= 65536, f'BIN has {len(raw)} bytes; Blue Pill Flash allows at most 65536')
    sp, reset = struct.unpack_from('<II', raw)
    require(0x20000000 < sp <= 0x20005000 and sp % 8 == 0 and reset == (syms['Reset_Handler'] | 1),
            f'Invalid vectors: SP=0x{sp:08x}, reset=0x{reset:08x}')
    sources = source_bytes(rt_root)
    config = sources[(BOARD / 'rtconfig.h').as_posix()].decode('utf-8')
    enabled = set(re.findall(r'^\s*#define[ \t]+(\w+)', config, re.M))
    require(REQUIRED_CONFIG <= enabled and 'RT_USING_NANO' not in enabled,
            f'Expected standard Device Ops/Serial/I2C; missing {sorted(REQUIRED_CONFIG - enabled)}')
    tx_poll_limit = re.search(r'^#define BSP_STM32_UART_V1_TX_TIMEOUT (\d+)\s*$', config, re.M)
    one_uart2_byte_cycles = (72_000_000 * 10 + 9_600 - 1) // 9_600
    require(tx_poll_limit and int(tx_poll_limit[1]) > one_uart2_byte_cycles,
            'UART TX completion poll limit must cover one SC8 byte at 9600 8N1 and 72 MHz')
    changes, diff = source_delta(nano_sources(), sources)
    require(changes, 'No source delta from the Nano baseline')
    out.mkdir(parents=True, exist_ok=False)
    derived = out / 'derived.bin'
    try:
        tool('objcopy', '-O', 'binary', elf, derived)
        require(derived.read_bytes() == raw, 'ELF/BIN load image differs')
    finally:
        derived.unlink(missing_ok=True)
    require(elf.read_bytes() == elf_raw and binary.read_bytes() == raw and link_map.read_bytes() == map_raw
            and source_bytes(rt_root) == sources, 'Image, map or source inputs changed during verification')
    review = out / 'review-inputs'
    review.mkdir()
    diff_file = review / 'changes.diff'
    diff_file.write_text(diff, encoding='utf-8', newline='\n')
    artifacts = {}
    for kind, name, data in (('elf', NAME + '.elf', elf_raw), ('bin', NAME + '.bin', raw),
                             ('map', NAME + '.map', map_raw)):
        path = out / name
        path.write_bytes(data)
        require(digest(path) == sha256(data).hexdigest(), f'Frozen artifact changed: {path}')
        artifacts[kind] = {'file': name, 'sha256': digest(path)}
    summary = {'baseline_commit': NANO_COMMIT, 'baseline_elf_sha256': NANO_SHA, 'artifacts': artifacts,
               'bin_bytes': len(raw), 'build_symbols': {'exports': sorted(exports(syms)), 'reset': hex(reset),
                                                        'static_sram_end': hex(syms['__bss_end']), 'owners': owners},
               'source_root': str(rt_root), 'input_sha256': {p: sha256(b).hexdigest() for p, b in sources.items()},
               'source_changes': changes, 'review_diff_sha256': digest(diff_file),
               'scope': 'Build/image and supplied source snapshot; runtime registration is checked separately in Renode'}
    (out / 'image-verification.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(f'Verified {len(raw)}-byte BIN; ELF SHA-256 {artifacts["elf"]["sha256"]}\nReceipt: {out / "image-verification.json"}')


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--elf', type=Path, default=BSP / 'rt-thread.elf')
    parser.add_argument('--bin', type=Path, default=BSP / 'rtthread.bin')
    parser.add_argument('--map', type=Path, default=BSP / 'rt-thread.map')
    parser.add_argument('--rt-root', type=Path, default=RT_ROOT,
                        help='RT-Thread tree to record; supply the parent build’s frozen input tree')
    parser.add_argument('--out', type=Path, required=True, help='fresh receipt directory outside archive/air/')
    args = parser.parse_args()
    try:
        freeze(args.elf.resolve(), args.bin.resolve(), args.map.resolve(), args.rt_root.resolve(), args.out.resolve())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
