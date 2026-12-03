#!/usr/bin/env python3
"""Run separate target Unity and uninstrumented SC8 release gates on Renode."""
from dataclasses import dataclass
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
OLD = HERE.parent / 'renode'
sys.path.insert(0, str(OLD))
import run_tests as base

ROOT = base.ROOT
RELEASE = ROOT / 'archive/sc8-aht20' / 'rtthread-blue-pill-st-cdc-sc8-aht20.elf'
UNITY_ELF = 'rtthread-blue-pill-sc8-unity-renode.elf'
UNITY_NAMES = (
    'test_query_datasheet_reply', 'test_usage_sends_nothing', 'test_6000_is_success_with_warning',
    'test_bad_crc_is_error', 'test_no_reply_is_timeout', 'test_partial_reply_is_timeout',
    'test_active_frame_alone_is_not_a_query_reply', 'test_active_frame_before_query_reply_is_ignored',
    'test_repeat_requests_once_each',
)
REQUEST = '64-69-03-5E-4E'
SAMPLE = '64-69-03-01-0A-02-00-00-00-00-00-00-9B-F0'
OUTSIDE = '64-69-03-01-70-17-00-00-00-00-00-00-58-6A'
ACTIVE = '42-4D-0C-51-09-A2-07-2B-01-35-05-81-20-08-00-AD'
CORRUPT = SAMPLE[:-2] + 'F1'
TRUNCATED = '64-69-03-01-0A-02'
REPL = HERE / 'blue-pill-sc8.repl'
UNITY_FLASH = HERE / 'unity-flash-tail.repl'
MODELS = [*(OLD / name for name in base.MODELS), HERE / 'Sc8Peer.cs']
FAULTS = re.compile(r'\[ERROR\]|There was an error|Could not execute|the receiver is not enabled|unhandled (?:read|write)|access bytes at non-existing peripheral', re.I)
SC8_REPORT = re.compile(r'^SC8_REPORT (\S+) TX=(\S*) RX=(\S*) REQ=(\d+) BAD=(\d+) SERIAL=([^\r\n]*)$', re.M)
AHT_REPORT = re.compile(r'^AHT20_REPORT (\S+) CRL=([\dA-F]{8}) ODR=([\dA-F]{4}) BUS=([^\r\n]*)$', re.M)


@dataclass(frozen=True)
class Case:
    name: str
    command: str
    lines: tuple[str, ...] = ()
    mode: int | None = None
    rx: str = ''
    error: bool = False
    aht_bus: tuple[str, ...] = ()
    wait: str = '0.100'


CASES = (
    Case('help', 'help'),
    Case('old-name-absent', 'co2', ('co2: command not found.',)),
    Case('sc8-usage', 'sc8 extra', ('Usage: sc8',), error=True),
    Case('sc8-sample', 'sc8', ('CO2: 522 ppm',), 0, SAMPLE),
    Case('sc8-repeat', 'sc8', ('CO2: 522 ppm',), 0, SAMPLE),
    Case('sc8-outside-spec', 'sc8', ('CO2: 6000 ppm (outside 400-5000 ppm spec)',), 1, OUTSIDE),
    Case('sc8-bad-crc', 'sc8', ('sc8: bad reply CRC',), 2, CORRUPT, True, wait='1.200'),
    Case('sc8-no-reply', 'sc8', ('sc8: response timeout',), 3, '', True, wait='1.200'),
    Case('sc8-partial-reply', 'sc8', ('sc8: response timeout',), 7, TRUNCATED, True, wait='1.200'),
    Case('sc8-active-only', 'sc8', ('sc8: response timeout',), 5, ACTIVE, True, wait='1.200'),
    Case('sc8-active-before-reply', 'sc8', ('CO2: 522 ppm',), 4, ACTIVE + '-' + SAMPLE),
    Case('aht20-after-sc8', 'aht20', ('Temperature: 22.64 C, Humidity: 24.51 %RH',),
         aht_bus=(base.STATUS, base.TRIGGER, base.BUSY, base.WARM), wait='0.250'),
    Case('aht20-repeat', 'aht20', ('Temperature: 22.64 C, Humidity: 24.51 %RH',),
         aht_bus=(base.STATUS, base.TRIGGER, base.BUSY, base.WARM), wait='0.250'),
    Case('legacy-temp', 'temp', ('die_est=25 C adc_raw=1775',)),
    Case('legacy-flashinfo', 'flashinfo', ('Flash total: 64 KiB', 'Flash base:  0x08000000', 'Flash end:   0x0800FFFF')),
    Case('legacy-version', 'version'),
)


def fail(condition, message):
    if not condition:
        raise ValueError(message)


def machine(elf, gate, *, log_level=1, platform=REPL, flash_kib=64):
    return [
        # Suppress asynchronous machine resume/pause INFO lines that can split
        # the two model evidence reports on the shared console. By default
        # keep warnings/errors for automated acceptance.
        f'logLevel {log_level}',
        'include ' + ' '.join(base.monitor_path(p) for p in MODELS),
        'mach create "blue-pill-sc8"',
        'machine LoadPlatformDescription ' + base.monitor_path(platform),
        *(['machine LoadPlatformDescription ' + base.monitor_path(UNITY_FLASH)] if gate == 'unity' else []),
        'sysbus LoadELF ' + base.monitor_path(elf),
        'sysbus.cpu VectorTableOffset 0x08000000',
        f'sysbus WriteWord 0x1ffff7e0 {flash_kib}',
        # Stock Renode GPIO does not supply STM32F1's floating-input CRL reset value.
        'sysbus WriteDoubleWord 0x40010800 0x44444444',
        'sysbus ReadDoubleWord 0x60000030',
    ]


def capture(out, name, command_lines):
    uart = out / (name + '.uart')
    return [f'sysbus.sc8Peer Observe "{name}"', f'sysbus.gpioPortB Observe "{name}"',
            base.capture_uart(uart), *command_lines, base.close_uart(uart),
            'sysbus.sc8Peer Report', 'sysbus.gpioPortB FixtureReport']


def script(elf, gate, out):
    lines = machine(elf, gate) + capture(out, 'boot', ['emulation RunFor "0.250"'])
    if gate == 'unity':
        return lines + capture(out, 'unity', [*base.rx_line('sc8_unity'), 'emulation RunFor "6.000"'])
    for case in CASES:
        if case.mode is not None:
            lines.append(f'sysbus WriteDoubleWord 0x60000020 {case.mode}')
        lines.extend(capture(out, case.name, [*base.rx_line(case.command), f'emulation RunFor "{case.wait}"']))
    return lines


def extract_monitor(out, names):
    monitor = (out / 'monitor.log').read_text(encoding='utf-8', errors='replace')
    fail(not FAULTS.search(monitor), 'Renode monitor/platform/UART error; see monitor.log')
    fail('0x00534338' in monitor, 'SC8 peer MMIO preflight missing')
    rows = SC8_REPORT.findall(monitor)
    aht = AHT_REPORT.findall(monitor)
    fail([row[0] for row in rows] == names, f'Incorrect ordered SC8 evidence labels: {rows!r}')
    fail([row[0] for row in aht] == names, f'Incorrect ordered AHT20 evidence labels: {aht!r}')
    return {row[0]: row[1:] for row in rows}, {row[0]: row[1:] for row in aht}


def verify_bus(name, observation, tx, rx, modes):
    tx_actual, rx_actual, count, bad, serial = observation
    fail((tx_actual, rx_actual, int(count), int(bad)) == (tx, rx, len(modes), 0),
         f'{name}: unexpected raw USART2 bus {observation!r}; expected TX={tx} RX={rx} requests={len(modes)}')
    events = []
    for mode, event in zip(modes, serial.split(';') if serial else [], strict=True):
        fields = event.split('/')
        # Check raw register configuration as well as native USART's baud calculation.
        selected_mode, baud, bits, parity, stop, *raw = fields
        apb1, apb2, crl, mapr, cr1, cr2, cr3 = (int(value, 16) for value in raw)
        pa2, pa3 = (crl >> 8) & 15, (crl >> 12) & 15
        fail((int(selected_mode), int(baud), int(bits), parity, stop) == (mode, 9600, 8, 'None', 'One')
             and (cr1 & 0x360c) == 0x200c and not cr2 & 0x3000 and not cr3 & 0x030a
             and apb1 & 0x20000 and apb2 & 0x04 and not mapr & 0x08
             and pa2 in (9, 10, 11) and pa3 in (4, 8),
             f'{name}: USART2 was not configured as PA2 TX/PA3 RX 9600 8N1: {event}')
        events.append(dict(mode=mode, baud=int(baud), bits=int(bits), parity=parity, stop=stop,
                           apb1enr=raw[0], apb2enr=raw[1], gpioa_crl=raw[2], afio_mapr=raw[3],
                           usart2_cr1=raw[4], usart2_cr2=raw[5], usart2_cr3=raw[6]))
    return dict(tx=tx_actual, rx=rx_actual, requests=int(count), unexpected_bytes=int(bad), serial=events)


def verify_boot(out, sc8, aht):
    uart = (out / 'boot.uart').read_bytes()
    fail(b'Thread Nano Operating System' in uart and uart.endswith(base.PROMPT) and uart.count(base.PROMPT) == 1,
         f'Bad Nano boot/prompt: {uart!r}')
    fail(aht['boot'] == ('44444444', '0000', ''), f'Unexpected I2C/GPIO boot state: {aht["boot"]!r}')
    return dict(name='boot', uart='boot.uart', sc8=verify_bus('boot', sc8['boot'], '', '', ()))


def verify_release(out):
    sc8, aht = extract_monitor(out, ['boot', *(c.name for c in CASES)])
    results = [verify_boot(out, sc8, aht)]
    for case in CASES:
        uart = out / (case.name + '.uart')
        observed = uart.read_bytes()
        prefix = (case.command + '\r\n').encode()
        fail(observed.startswith(prefix) and observed.endswith(base.PROMPT) and observed.count(base.PROMPT) == 1,
             f'{case.name}: bad command echo or missing returned prompt: {observed!r}')
        body = observed[len(prefix):-len(base.PROMPT)]
        if case.name == 'help':
            for name in ('sc8', 'aht20', 'help', 'version', 'flashinfo', 'temp'):
                fail(re.search(rb'^' + name.encode() + rb'\s+-', body, re.M), f'help: {name} not listed: {body!r}')
            fail(b'sc8_unity' not in body, 'release help unexpectedly exports Unity')
        elif case.name == 'legacy-version':
            fail(b'Thread Nano Operating System' in body, f'Unexpected version reply: {body!r}')
        else:
            required = ''.join(line + '\r\n' for line in case.lines).encode()
            if case.error:
                fail(re.fullmatch(re.escape(required) + rb'sc8: command failed -[1-9]\d*\.\r\n', body),
                     f'{case.name}: expected {required!r} followed by MSH failure status, got {body!r}')
            else:
                fail(body == required, f'{case.name}: expected {required!r}, got {body!r}')
        bus = verify_bus(case.name, sc8[case.name], REQUEST if case.mode is not None else '',
                         case.rx, () if case.mode is None else (case.mode,))
        crl, odr, i2c = aht[case.name]
        fail((crl, odr, i2c) == ('44444444', '0000', ';'.join(case.aht_bus)),
             f'{case.name}: AHT20 bus or pin restoration regression: {aht[case.name]!r}')
        results.append(dict(name=case.name, uart=uart.name, sc8=bus, aht20_bus=list(case.aht_bus),
                            aht20_triggers=case.aht_bus.count(base.TRIGGER)))
    return dict(tests_passed=len(results), cases=results)


def verify_unity(out):
    sc8, aht = extract_monitor(out, ['boot', 'unity'])
    boot = verify_boot(out, sc8, aht)
    text = (out / 'unity.uart').read_bytes().decode('ascii').replace('\r\n', '\n')
    passes = re.findall(r'^(?:[^:\n]*[/\\])?test_sc8\.c:\d+:([^:\n]+):PASS$', text, re.M)
    totals = re.findall(r'^(\d+) Tests (\d+) Failures (\d+) Ignored[ \t]*$', text, re.M)
    fail(text.startswith('sc8_unity\n') and text.endswith('msh >') and re.search(r'^OK$', text, re.M)
         and totals == [(str(len(UNITY_NAMES)), '0', '0')] and tuple(passes) == UNITY_NAMES,
         f'Bad target Unity result: {totals!r}, {passes!r}; see unity.uart')
    modes = (0, 1, 2, 3, 7, 5, 4, 0, 0)
    bus = verify_bus('unity', sc8['unity'], '-'.join([REQUEST] * len(modes)),
                     '-'.join((SAMPLE, OUTSIDE, CORRUPT, TRUNCATED, ACTIVE, ACTIVE, SAMPLE, SAMPLE, SAMPLE)), modes)
    fail(aht['unity'] == ('44444444', '0000', ''), 'Unity SC8 cases unexpectedly touched AHT20 bus')
    return dict(tests_passed=len(passes), failures=0, ignored=0, cases=passes, boot=boot, sc8=bus)


def run(elf, gate, out, renode, expected_sha):
    fail(elf.is_file(), f'ELF missing: {elf}')
    elf_hash = base.digest(elf)
    fail(expected_sha is None or elf_hash == expected_sha, f'Unexpected ELF hash: {elf_hash}')
    inputs = (Path(__file__), OLD / 'run_tests.py', OLD / 'blue-pill.repl', REPL, *MODELS,
              *((UNITY_FLASH,) if gate == 'unity' else ()))
    inputs_hash = {p.resolve(): base.digest(p) for p in inputs}
    nm_tool = ROOT / 'workspace/toolchain/bin/arm-none-eabi-nm.exe'
    nm_cmd = [str(nm_tool), '--defined-only', str(elf)]
    nm = subprocess.check_output(nm_cmd, text=True, timeout=15)
    names = set(re.findall(r'^\w+ [A-Za-z] (\S+)$', nm, re.M))
    is_unity = {'UnityBegin', 'UnityEnd', '__fsym_sc8_unity'}
    fail((is_unity <= names if gate == 'unity' else names.isdisjoint(is_unity)) and 'msh_exec' in names,
         'Wrong gate ELF: unexpected Unity or missing real MSH code')
    # A provided known baseline may intentionally lack __fsym_sc8; its live MSH must fail the gate.
    version = subprocess.check_output([str(renode), '--version'], text=True, timeout=15).strip()
    fail(version.splitlines()[0] == base.VERSION, f'Expected {base.VERSION}, got {version!r}')
    out.mkdir(parents=True, exist_ok=False)
    resc = out / 'run.resc'
    resc.write_text('\n'.join(script(elf, gate, out)) + '\n', encoding='utf-8')
    (out / 'symbols.txt').write_text(nm, encoding='utf-8')
    args = [str(renode), '--disable-gui', '--console', '--plain', '--hide-analyzers',
            '--config', str(out / 'renode.config'), '-e', f'include {base.monitor_path(resc)}; quit']
    with (out / 'monitor.log').open('wb') as monitor:
        subprocess.run(args, cwd=out, stdin=subprocess.DEVNULL, stdout=monitor, stderr=subprocess.STDOUT,
                       timeout=120, check=True)
    fail(base.digest(elf) == elf_hash and all(base.digest(path) == sha for path, sha in inputs_hash.items()),
         'ELF or simulator inputs changed while running')
    result = (verify_unity if gate == 'unity' else verify_release)(out)
    fail({'__fsym_sc8', '__fsym_aht20'} <= names and '__fsym_co2' not in names,
         'Missing a real command or the retired co2 name is still linked')
    evidence = [resc, out / 'monitor.log', out / 'symbols.txt', *sorted(out.glob('*.uart'))]
    summary = dict(gate=gate, renode=version, monitor_command=args, nm_command=nm_cmd,
                   runner_command=[sys.executable, *sys.argv], elf=str(elf), elf_sha256=elf_hash,
                   input_sha256={p.relative_to(ROOT).as_posix(): sha for p, sha in inputs_hash.items()},
                   evidence_sha256={p.name: base.digest(p) for p in evidence}, **result)
    (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(f'{gate}: {result["tests_passed"]}/{result["tests_passed"]} PASS ({elf_hash}); {out}')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('gate', choices=('unity', 'release'))
    p.add_argument('--elf', type=Path)
    p.add_argument('--expect-sha256')
    p.add_argument('--renode', type=Path, default=base.TOOL)
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args()
    if a.gate == 'unity' and a.elf is None:
        p.error('unity requires --elf')
    try:
        run((a.elf or RELEASE).resolve(), a.gate, a.out.resolve(), a.renode.resolve(), a.expect_sha256)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
