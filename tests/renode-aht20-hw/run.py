#!/usr/bin/env python3
"""Run hardware AHT20 Unity or exact-release firmware on Renode's Cortex-M3."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LEGACY = HERE.parent / 'renode'
sys.path.insert(0, str(LEGACY))
from run_tests import (MODELS, TOOL, VERSION, PROMPT, capture_uart, close_uart,
                       digest, monitor_path, rx_line)

OUT = ROOT / 'sc8-aht20/renode-aht20-hw'
RELEASE = OUT.parent / 'rtthread-blue-pill-st-cdc-sc8-aht20.elf'
RELEASE_SHA = '4038ffa52a2a2689a5100d1a8f802968916d1edf6db6e9ba81eaab7e44b1d3b8'
BUILD_NAME = 'rtthread-blue-pill-aht20-hw-unity-renode.elf'
MODELS = [*(LEGACY / name for name in MODELS), HERE / 'Aht20I2cSensor.cs']
OVERLAY = HERE / 'i2c-overlay.repl'

STATUS = 'r:18'
TRIGGER = 'w:AC-33-00'
BUSY = 'r:98-00-00-00-00-00-D9'
FRAME = 'r:18-3E-BD-25-CF-BD-E1'
CRC = 'r:18-3E-BD-25-CF-BD-E0'
READING = 'Temperature: 22.64 C, Humidity: 24.51 %RH'
LEGACY_BUS = ('r:71:18:N', 'w:70:AC-33-00', 'r:71:98-00-00-00-00-00-D9:AAAAAAN',
              'r:71:18-3E-BD-25-CF-BD-E1:AAAAAAN')


@dataclass(frozen=True)
class Case:
    name: str
    command: str
    message: str
    transactions: tuple = ()
    mode: int = 0
    gpio_mode: int = 0
    error: int | None = None
    legacy: tuple = ()
    preowned: bool = False


RELEASE_CASES = (
    Case('legacy-before', 'aht20', READING, legacy=LEGACY_BUS),
    Case('hw-sample', 'aht20_hw', READING, (STATUS, TRIGGER, BUSY, FRAME)),
    Case('hw-sample-preowned-gpio', 'aht20_hw', READING, (STATUS, TRIGGER, BUSY, FRAME), preowned=True),
    Case('hw-bad-crc', 'aht20_hw', 'aht20_hw: CRC mismatch', (STATUS, TRIGGER, BUSY, CRC), mode=1, error=-1),
    Case('hw-busy-timeout', 'aht20_hw', 'aht20_hw: measurement timeout', (STATUS, TRIGGER, *(BUSY,) * 5), mode=2, error=-1),
    Case('hw-usage', 'aht20_hw extra', 'Usage: aht20_hw', error=-10),
    Case('hw-uncalibrated', 'aht20_hw', 'aht20_hw: sensor not calibrated', ('r:00',), mode=3, error=-1),
    Case('hw-unplugged-stock-timeout', 'aht20_hw', 'aht20_hw: I2C1 timeout', mode=4, error=-1),
    Case('hw-held-scl', 'aht20_hw', 'aht20_hw: I2C bus held low', gpio_mode=3, error=-1),
    Case('hw-recovery', 'aht20_hw', READING, (STATUS, TRIGGER, BUSY, FRAME)),
    Case('legacy-after', 'aht20', READING, legacy=LEGACY_BUS),
)


# Reuse the existing Blue Pill base, GPIO sensor and UART byte pacing unchanged.
def boot(elf):
    return [
        'include ' + ' '.join(monitor_path(path) for path in MODELS),
        'mach create "blue-pill"',
        f'machine LoadPlatformDescription {monitor_path(LEGACY / "blue-pill.repl")}',
        f'machine LoadPlatformDescription {monitor_path(OVERLAY)}',
        f'sysbus LoadELF {monitor_path(elf)}',
        'sysbus.cpu VectorTableOffset 0x08000000',
        'sysbus WriteWord 0x1ffff7e0 64',
    ]


# Marker prints do not touch target peripherals or inject console output.
def virtual_state():
    return [f'sysbus ReadDoubleWord 0x{address:08x}' for address in (0x40021018, 0x4002101C, 0x40021010, 0x40010004)]


def release_script(out, elf):
    uart = out / 'boot.uart'
    script = [*boot(elf), capture_uart(uart), 'emulation RunFor "0.250"', close_uart(uart),
              'sysbus.hwAht20Control Report "boot"', *virtual_state(), 'sysbus LogPeripheralAccess sysbus.i2c1 true']
    for case in RELEASE_CASES:
        uart = out / (case.name + '.uart')
        if case.preowned:
            script += ['sysbus WriteDoubleWord 0x40021018 0x401d', 'sysbus WriteDoubleWord 0x40010c00 0x44442444',
                       'sysbus WriteDoubleWord 0x40010c0c 0x4080']
        if case.mode == 4:
            script += ['sysbus LogPeripheralAccess sysbus.i2c1 false']
        script += [f'sysbus WriteDoubleWord 0x60000020 {case.mode}', f'sysbus WriteDoubleWord 0x60000000 {case.gpio_mode}',
                   f'sysbus.gpioPortB Observe "{case.name}"', capture_uart(uart), *rx_line(case.command),
                   'emulation RunFor "0.500"', close_uart(uart), f'sysbus.hwAht20Control Report "{case.name}"', *virtual_state(),
                   'sysbus.gpioPortB FixtureReport']
        if case.mode == 4:
            script += ['sysbus LogPeripheralAccess sysbus.i2c1 true']
        if case.preowned:
            script += ['sysbus WriteDoubleWord 0x40010c00 0x44444444', 'sysbus WriteDoubleWord 0x40010c0c 0',
                       'sysbus WriteDoubleWord 0x40021018 0x4015']
    return script


def unity_script(out, elf):
    uart = out / 'unity.uart'
    return [*boot(elf), capture_uart(uart), 'emulation RunFor "0.250"', *rx_line('aht20_hw_unity'),
            'emulation RunFor "3.000"', close_uart(uart)]


def probe_script(out, elf):
    # Peripheral-level proof: one-byte F1 RX (STOP before DR), then unknown-address NACK.
    write = lambda o, v: f'sysbus WriteDoubleWord 0x{0x40005400 + o:08x} 0x{v:x}'
    read = lambda o: f'sysbus ReadDoubleWord 0x{0x40005400 + o:08x}'
    tick = 'emulation RunFor "0.001"'
    return [*boot(elf), 'sysbus.cpu IsHalted true', 'sysbus WriteDoubleWord 0x40021018 8',
            'sysbus WriteDoubleWord 0x4002101c 0x200000', 'sysbus WriteDoubleWord 0x40010c00 0xee444444',
            write(4, 36), write(0x1c, 180), write(0x20, 37), write(0, 1), write(0, 0x101), read(0x14),
            write(0x10, 0x71), read(0x14), read(0x18), write(0, 0x201), tick,
            read(0x14), read(0x10), read(0x14), 'sysbus.hwAht20Control Report "probe-status"',
            write(0, 0x101), read(0x14), write(0x10, 0x73), tick, read(0x14), read(0x18),
            write(0, 0x201), 'sysbus.hwAht20Control Report "probe-unknown-address"']


def execute(renode, out, script):
    resc = out / 'run.resc'
    resc.write_text('\n'.join(script) + '\n', encoding='utf-8')
    with (out / 'monitor.log').open('wb') as log:
        subprocess.run([str(renode), '--disable-gui', '--console', '--plain', '--hide-analyzers',
                        '--config', str(out / 'renode.config'), '-e', f'include {monitor_path(resc)}; quit'],
                       cwd=out, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                       timeout=120, check=True)
    monitor = (out / 'monitor.log').read_text(encoding='utf-8', errors='replace')
    if re.search(r'\[ERROR\]|There was an error|Could not execute|No such command or device|the receiver is not enabled', monitor):
        raise ValueError('Renode monitor/platform error; see monitor.log')
    return monitor


def verify_release(out, monitor):
    boot_uart = (out / 'boot.uart').read_bytes()
    if b'Thread Nano Operating System' not in boot_uart or not boot_uart.endswith(PROMPT) or boot_uart.count(PROMPT) != 1:
        raise ValueError(f'Unexpected boot transcript: {boot_uart!r}')
    hw = re.findall(r'^AHT20_HW_REPORT (\S+) BUS=([^\n]*) FAULTS=(\d+)\n+((?:0x[\da-fA-F]{8}\n+){4})', monitor, re.M)
    sw = re.findall(r'^AHT20_REPORT (\S+) CRL=([\dA-F]{8}) ODR=([\dA-F]{4}) BUS=([^\n]*)$', monitor, re.M)
    labels = [case.name for case in RELEASE_CASES]
    if [r[0] for r in hw] != ['boot', *labels] or [r[0] for r in sw] != labels:
        raise ValueError(f'Incomplete/unordered bus report: {hw!r}, {sw!r}')
    if hw[0][1:3] != ('', '0'):
        raise ValueError(f'Unexpected boot sensor activity: {hw[0]!r}')
    baseline = tuple(int(v, 16) for v in hw[0][3].split())
    if baseline[0] != 0x4015 or baseline[1] & (1 << 21):
        raise ValueError(f'Unexpected boot clocks: {baseline!r}')
    results = [{'name': 'boot', 'rcc_afio': baseline}]
    segments = re.split(r'^AHT20_HW_REPORT \S+ BUS=[^\n]*$', monitor, flags=re.M)[1:-1]
    for case, (_, bus, faults, state), (_, crl, odr, legacy), segment in zip(RELEASE_CASES, hw[1:], sw, segments, strict=True):
        if case.transactions:
            rate = re.findall(r'WriteUInt32 to 0x(20|1C) \((?:RiseTime|ClockControl)\), value 0x([\dA-F]+)', segment)
            if rate != [('20', '25'), ('1C', 'B4')]:
                raise ValueError(f'{case.name}: missing 100 kHz CCR/TRISE programming: {rate!r}')
        elif case.mode == 4:
            if segment.count('Child address changed to 0x38, but target is not registered') != 1:
                raise ValueError(f'{case.name}: stock I2C1 did not observe an absent child at 0x38')
        elif 'WriteUInt32 to 0x' in segment:
            raise ValueError(f'{case.name}: unexpected I2C1 register write')
        lines = [case.command, case.message]
        if case.error is not None:
            lines.append(f'aht20_hw: command failed {case.error}.')
        expected = '\r\n'.join([*lines, '']).encode('ascii') + PROMPT
        actual = (out / (case.name + '.uart')).read_bytes()
        if actual != expected:
            raise ValueError(f'{case.name}: UART expected {expected!r}, got {actual!r}')
        bus = tuple(bus.split(';')) if bus else ()
        legacy = tuple(legacy.split(';')) if legacy else ()
        state = tuple(int(v, 16) for v in state.split())
        preserved = (0x401d, *baseline[1:]) if case.preowned else baseline
        pin_baseline = ('44442444', '4080') if case.preowned else ('44444444', '0000')
        # The software GPIO fixture may record AF-OD as an unknown mode; it must not see
        # software transactions during hardware tests and is freshly reset before each case.
        if (bus != case.transactions or faults != '0' or state != preserved or (crl, odr) != pin_baseline
                or (legacy != case.legacy if case.legacy else any(x != 'PB6_PB7_NOT_FLOATING_OR_OPEN_DRAIN' for x in legacy))):
            raise ValueError(f'{case.name}: bus={bus!r}, faults={faults}, legacy={legacy!r}, state={state!r}, GPIO={crl}/{odr}')
        results.append({'name': case.name, 'hardware_bus': bus, 'software_bus': legacy, 'triggers': bus.count(TRIGGER),
                        'gpio_crl': crl, 'gpio_odr': odr, 'rcc_afio': state})
    return results


UNITY_NAMES = [
    'test_single_hardware_sample', 'test_preregistered_gpio_is_restored', 'test_usage_never_uses_bus',
    'test_rejects_bad_crc', 'test_busy_is_bounded_without_retrigger', 'test_rejects_uncalibrated',
    'test_unplugged_sensor_times_out_in_stock_renode', 'test_held_scl_does_not_put_a_trigger_on_bus',
    'test_legacy_gpio_command_still_works',
]


def verify_unity(out, monitor):
    text = (out / 'unity.uart').read_bytes().decode('ascii').replace('\r\n', '\n')
    summary = re.findall(r'^(\d+) Tests (\d+) Failures (\d+) Ignored[ \t]*$', text, re.M)
    passes = re.findall(r'^.+:\d+:([^:\n]+):PASS$', text, re.M)
    if (summary != [(str(len(UNITY_NAMES)), '0', '0')] or passes != UNITY_NAMES or not text.endswith('msh >')
            or 'msh >aht20_hw_unity\n' not in text or '\nOK\n' not in text):
        raise ValueError(f'Target Unity did not pass; summary={summary!r}; passed={passes!r}; see unity.uart')
    return [{'name': name} for name in passes]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('gate', choices=('unity', 'release', 'probe'))
    parser.add_argument('--elf', type=Path, help='Unity/test image, or an alternate frozen release with --elf-sha256')
    parser.add_argument('--elf-sha256', help='Independently supplied SHA-256 for an alternate frozen release')
    parser.add_argument('--renode', type=Path, default=TOOL)
    parser.add_argument('--out', type=Path, help='New evidence directory')
    args = parser.parse_args()
    if args.gate == 'release' and (args.elf is None) != (args.elf_sha256 is None):
        parser.error('alternate release requires both --elf and --elf-sha256')
    if args.elf_sha256 is not None and (args.gate != 'release' or not re.fullmatch('[0-9a-f]{64}', args.elf_sha256)):
        parser.error('--elf-sha256 must be a lowercase 64-digit hexadecimal release SHA-256')
    if args.gate != 'release' and args.elf is None:
        parser.error('--elf is required for unity and probe')
    elf = (args.elf or RELEASE).resolve()
    out = args.out.resolve() if args.out else None
    try:
        if out is None:
            OUT.mkdir(parents=True, exist_ok=True)
            out = Path(tempfile.mkdtemp(prefix=args.gate + '-', dir=OUT))
        else:
            out.mkdir(parents=True, exist_ok=False)
        renode = args.renode.resolve()
        version = subprocess.check_output([str(renode), '--version'], timeout=15, text=True).strip()
        if version.splitlines()[0] != VERSION:
            raise ValueError(f'Expected {VERSION}; got {version!r}')
        files = [*MODELS, OVERLAY, LEGACY / 'blue-pill.repl', LEGACY / 'run_tests.py', Path(__file__), elf]
        if args.gate == 'release':
            files.append(elf.with_suffix('.bin'))
        hashes = {str(path): digest(path) for path in files}
        if args.gate == 'release' and hashes[str(elf)] != (args.elf_sha256 or RELEASE_SHA):
            raise ValueError(f'Release ELF differs from the frozen candidate: {hashes[str(elf)]}')
        script = {'release': release_script, 'unity': unity_script, 'probe': probe_script}[args.gate](out, elf)
        monitor = execute(renode, out, script)
        if any(digest(Path(path)) != sha for path, sha in hashes.items()):
            raise ValueError('ELF or simulator input changed during execution')
        cases = {'release': verify_release, 'unity': verify_unity, 'probe': lambda *_: []}[args.gate](out, monitor)
        receipts = {p.name: digest(p) for p in out.iterdir() if p.name == 'run.resc' or p.name == 'monitor.log' or p.suffix == '.uart'}
        report = {'gate': args.gate, 'renode': version, 'elf': str(elf), 'elf_sha256': hashes[str(elf)],
                  'physical_board_touched': False, 'tests_passed': len(cases), 'cases': cases,
                  'input_sha256': hashes, 'evidence_sha256': receipts}
        if args.gate == 'release':
            report['bin_sha256'] = hashes[str(elf.with_suffix('.bin'))]
        (out / 'summary.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        for case in cases:
            print('PASS', case['name'])
        print(f'{args.gate}: {len(cases)} tests passed; ELF SHA-256 {report["elf_sha256"]}; evidence: {out}')
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}\nEvidence directory: {out}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
