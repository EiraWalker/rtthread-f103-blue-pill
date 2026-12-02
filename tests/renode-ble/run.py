#!/usr/bin/env python3
"""Exercise the uninstrumented Blue Pill DX32 UART and native MSH in Renode."""

import argparse
from dataclasses import dataclass, replace
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
AIR = HERE.parent / 'renode-air'
sys.dont_write_bytecode = True


def load_harness(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f'Cannot load test harness {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


air = load_harness('air_harness', AIR / 'run.py')
acceptance = load_harness('air_acceptance', AIR / 'acceptance.py')

sc8, base, fail = air.sc8, air.base, air.sc8.fail
PLATFORMS = {
    'portable-64k': (64, HERE / 'blue-pill-ble.repl'),
    'candidate-128k': (128, HERE / 'blue-pill-ble-128k-candidate.repl'),
}
FIXTURES = {'ready': base.WARM, 'bad-crc': base.BAD_CRC, 'cold': base.COLD}
WIRE_VALUES = {'ready': (2264, 2451, 522), 'bad-crc': (None, None, 522), 'cold': (-1250, 7500, 522)}
EDIT_PART = b'cleax\x08'
EDIT_END = b'r\r'
ALLOW = b'ble msh on\r'
CLAIM = b'\x1d'
AIR_STATUS = b'air ble status\r'
REMOTE_AIR_PHASE = 'remote-air-status'
# The stock UART transfers bytes through its IRQ instead of exercising the
# GPIO pads. Check those independent register settings after boot as well.
UART3_REGS = {
    'rcc_cfgr': 0x40021004, 'rcc_apb1enr': 0x4002101C, 'rcc_apb2enr': 0x40021018,
    'gpiob_crh': 0x40010C04, 'gpiob_odr': 0x40010C0C, 'afio_mapr': 0x40010004, 'brr': 0x40004808,
    'cr1': 0x4000480C, 'cr2': 0x40004810, 'cr3': 0x40004814, 'nvic_iser1': 0xE000E104,
}
PORT = {'local': 'sysbus.usart1', 'ble': 'sysbus.usart3'}


@dataclass(frozen=True)
class Phase:
    name: str
    source: str = 'local'
    rx: bytes = b''
    settled: int = 250
    until: int | None = None
    fixture: str | None = None
    readings: str | None = None
    sample_count: int | None = None
    sequence: int | None = None
    deadline: int | None = None


BOOT = Phase('boot', fixture='ready')
FIRST_MUTED_SAMPLE = (
    Phase('before-first-deadline', until=4900),
    Phase('first-snapshot-muted', until=5350, readings='ready'),
    Phase('local-air-status-default', rx=AIR_STATUS),
    Phase('retired-air-send', rx=b'air send\r'),
    Phase('plain-air-on-demand', rx=b'air\r', readings='ready'),
    Phase('sensor-on-demand', rx=b'air sensor\r', readings='ready'),
    Phase('local-air-enable', rx=b'air ble enable\r'),
)
DISABLED_SHELL = (
    # Try claim, unauthorized enable and a command that would produce sensor
    # traffic at the first boot prompt, before sending anything to USART1.
    Phase('ble-disabled-on-boot', 'ble', CLAIM + ALLOW + b'air\r'),
    Phase('device-registration', rx=b'list device\r'),
    Phase('local-console-route-fixed', rx=b'console set uart3\r'),
    Phase('local-native-edit', rx=EDIT_PART + EDIT_END),
    Phase('ble-disabled-partial-input', 'ble', b'untrusted'),
)
CLAIM_SHELL = (
    Phase('local-authorize-ble', rx=ALLOW),
    Phase('ble-armed-before-claim', 'ble', AIR_STATUS),
    Phase('remote-claim-ble', 'ble', CLAIM),
    Phase('remote-console-route-fixed', 'ble', b'console set uart1\r'),
    Phase('remote-native-edit-partial', 'ble', EDIT_PART),
    Phase('remote-native-edit-complete', 'ble', EDIT_END),
    Phase(REMOTE_AIR_PHASE, 'ble', AIR_STATUS),
)
ENABLED_TELEMETRY = (
    Phase('enable-does-not-replay', until=9900),
    Phase('periodic-air-ready', until=10350, readings='ready', sequence=2, deadline=10000),
    Phase('before-crc-failure', until=14900, fixture='bad-crc'),
    Phase('periodic-air-bad-crc', until=15350, readings='bad-crc', sequence=3, deadline=15000),
)
PREEMPT_SHELL = (
    Phase('remote-command-before-preemption', 'ble', AIR_STATUS[:-1]),
    Phase('local-preempt-ble', rx=b'\x03'),
    Phase('ble-disabled-after-preemption', 'ble', b'\r' + CLAIM + AIR_STATUS),
    Phase('local-shell-after-preemption', rx=EDIT_PART + EDIT_END),
)
WATCH_AND_RECOVERY = (
    Phase('local-air-disable', rx=b'air ble disable\r'),
    Phase('local-air-status-disabled', rx=AIR_STATUS),
    # Change the fixture before watch: the cached CRC failure, not a new cold
    # measurement, must be shown initially. Only the periodic sampler may read.
    Phase('watch-initial', rx=b'air watch\r', fixture='cold'),
    Phase('watch-before-next-deadline', until=19900),
    # Keep RX active at the 20 s deadline while watch displays the background sample.
    Phase('watch-periodic-sample-muted', rx=b'x' * 205, until=20350, readings='cold'),
    Phase('watch-after-deadline', until=23500),
    Phase('watch-stop', rx=b'\x03'),
    Phase('local-air-reenable', rx=b'air ble enable\r', until=24900),
    Phase('periodic-air-recovery', until=25350, readings='cold', sequence=5, deadline=25000),
    Phase('local-air-disable-final', rx=b'air ble disable\r'),
)
REVOKE_SHELL = (
    Phase('local-rearm-ble', rx=ALLOW),
    Phase('remote-reclaim-ble', 'ble', CLAIM),
    Phase('remote-rearm-denied', 'ble', ALLOW),
    Phase('remote-close-ble', 'ble', b'ble msh off\r'),
    Phase('ble-disabled-after-close', 'ble', CLAIM + AIR_STATUS),
    Phase('local-arm-for-unclaimed-expiry', rx=ALLOW, settled=60250, readings='cold', sample_count=12),
    Phase('ble-disabled-after-unclaimed-expiry', 'ble', CLAIM + AIR_STATUS),
    Phase('local-arm-for-owned-expiry', rx=ALLOW),
    Phase('remote-claim-before-expiry', 'ble', CLAIM),
    Phase('remote-partial-before-expiry', 'ble', AIR_STATUS[:-1], settled=59000, readings='cold', sample_count=12),
    Phase('owned-window-expires', settled=1000),
    Phase('ble-disabled-after-owned-expiry', 'ble', b'\r' + CLAIM + AIR_STATUS),
    Phase('local-shell-after-expiry', rx=EDIT_PART + EDIT_END),
)


def uart_path(out, phase, route):
    return out / (f'{phase}.uart' if route == 'local' else f'{phase}.ble.uart')


def advance(ms):
    return f'emulation RunFor "{ms // 1000}.{ms % 1000:03}"'


def timeline(phases):
    now = 0
    for phase in phases:
        rx_ms = 2 * len(phase.rx)
        end = phase.until if phase.until is not None else now + rx_ms + phase.settled
        fail(end > now + rx_ms, f'{phase.name}: invalid guest time window {now}..{end}')
        yield phase, now, end, end - now - rx_ms
        now = end


def script(elf, out, phases, profile, *, interactive=False):
    flash_kib, platform = PLATFORMS[profile]
    lines = sc8.machine(elf, 'release', log_level=3 if interactive else 1,
                        platform=platform, flash_kib=flash_kib)
    if interactive:
        return lines + ['start']
    for phase, _start, _end, settle in timeline(phases):
        if phase.fixture:
            lines += [f'sysbus.gpioPortB SetScenario "{phase.fixture}"', 'sysbus WriteDoubleWord 0x60000020 0']
        lines += [f'sysbus.sc8Peer Observe "{phase.name}"', f'sysbus.gpioPortB Observe "{phase.name}"']
        backends = {uart: base.monitor_path(uart_path(out, phase.name, route)) for route, uart in PORT.items()}
        lines += [f'{uart} CreateFileBackend {path} true' for uart, path in backends.items()]
        for char in phase.rx:
            lines += [f'{PORT[phase.source]} WriteChar 0x{char:02x}', advance(2)]
        lines += [advance(settle)]
        lines += [f'{uart} CloseFileBackend {path}' for uart, path in backends.items()]
        lines += ['sysbus.sc8Peer Report', 'sysbus.gpioPortB FixtureReport']
        if phase == BOOT:
            lines += ['echo "UART3_REGS_BEGIN"', *(f'sysbus ReadDoubleWord 0x{address:08x}'
                                                  for address in UART3_REGS.values()), 'echo "UART3_REGS_END"']
    return lines


def verify_uart3(monitor):
    match = re.search(r'^UART3_REGS_BEGIN\n(.*?)^UART3_REGS_END$', monitor, re.M | re.S)
    if match is None:
        raise ValueError('Missing USART3 register report; see monitor.log')
    words = re.findall(r'^0x[0-9a-fA-F]{8}$', match[1], re.M)
    fail(len(words) == len(UART3_REGS), f'Incorrect USART3 register report: {words!r}')
    registers = dict(zip(UART3_REGS, (int(word, 16) for word in words), strict=True))
    # HSE (8 MHz) /1 -> PLL x9 -> AHB /1 -> APB1 /2 (36 MHz).
    cfgr = registers['rcc_cfgr']
    clock_ok = (cfgr & 0xf == 0xa and cfgr & 0xf0 == 0
                and cfgr & 0x700 == 0x400 and cfgr & 0x3f0000 == 0x1d0000)
    # USART3EN/IOPBEN; PB10 alternate push-pull/PB11 input pull-up and default remap.
    # Verify 115200 (BRR tie), UE/RE/TE/RXNEIE, M/PCE=0, STOP=00, no CTS/RTS or DMA.
    fail(clock_ok
         and registers['rcc_apb1enr'] & (1 << 18) and registers['rcc_apb2enr'] & (1 << 3)
         and (registers['gpiob_crh'] >> 8) & 0xf in (9, 10, 11)
         and (registers['gpiob_crh'] >> 12) & 0xf == 8 and registers['gpiob_odr'] & (1 << 11)
         and not registers['afio_mapr'] & 0x30 and registers['brr'] in (0x138, 0x139)
         and registers['cr1'] & 0x362c == 0x202c and not registers['cr2'] & 0x3000
         and not registers['cr3'] & 0x03ca and registers['nvic_iser1'] & (1 << (39 - 32)),
         f'USART3 not initialized with PB10/PB11, 115200 8N1 and RX IRQ 39: {registers!r}')
    return registers


def verify_wire(phase, local, ble, *, needs_separator):
    # Native MSH leaves a prompt/edit without a newline. The stream needs a
    # single LF before an asynchronous record in that case, but no extra LF
    # when the previous output already ended at a line boundary.
    record = ble[1:] if needs_separator and ble.startswith(b'\n') else ble
    match = re.fullmatch(rb'@AIR \{"v":2,"sequence":([1-9]\d*),"elapsed_ms":([1-9]\d*),'
                         rb'"temp_centi":(?:-?\d+|null),"rh_centi":(?:\d+|null),"co2_ppm":(?:\d+|null)\}\n', record)
    if local or match is None or needs_separator != ble.startswith(b'\n'):
        raise ValueError(f'{phase.name}: expected one asynchronous UART3 v2 frame and no USART1 output: {local!r}, {ble!r}')
    if phase.readings is None or phase.deadline is None or phase.until is None:
        raise ValueError(f'{phase.name}: missing expected readings or telemetry timing')
    seq, elapsed = map(int, match.groups())
    temp, rh, co2 = WIRE_VALUES[phase.readings]
    expected = dict(v=2, sequence=phase.sequence, elapsed_ms=elapsed, temp_centi=temp, rh_centi=rh, co2_ppm=co2)
    fail(seq == phase.sequence and record == b'@AIR ' + json.dumps(expected, separators=(',', ':')).encode() + b'\n',
         f'{phase.name}: wrong sequence or sensor values: {ble!r} != {expected!r}')
    # AHT20 conversion includes its busy response and sleeps before completion.
    fail(phase.deadline + 80 <= elapsed <= phase.until,
         f'{phase.name}: elapsed_ms={elapsed} is not completion uptime for the {phase.deadline}ms deadline')
    return expected


def verify_status(name, phase, local, ble, enabled):
    accepted, other = (local, ble) if phase.source == 'local' else (ble, local)
    body = acceptance.command_body(fail, accepted, name, base.PROMPT, command=phase.rx[:-1].decode('ascii'))
    state = 'enabled' if enabled else 'disabled'
    fail(not other and body == f'air: BLE telemetry {state}\n',
         f'{name}: wrong telemetry control reply or unexpected output on other route: {local!r}, {ble!r}')


def verify_watch_text(label, output, *, cached_failure):
    # No prompt until Ctrl+C; timestamp and values belong to the snapshot.
    body = acceptance.command_body(fail, output, label, base.PROMPT,
                                   command='air watch' if cached_failure else None, returns_to_prompt=False)
    values, diagnostic = acceptance.DASHBOARDS['air-partial' if cached_failure else 'air-cold']
    acceptance.verify_dashboard(fail, body, label, values, diagnostic,
                                elapsed=f'elapsed 00:00:{15 if cached_failure else 20}')


def verify(out, phases, padding):
    monitor = acceptance.check_monitor(sc8, out, padding, ble_uart=True)
    labels = [phase.name for phase in phases]
    sc8_rows, aht_rows = sc8.SC8_REPORT.findall(monitor), sc8.AHT_REPORT.findall(monitor)
    fail([r[0] for r in sc8_rows] == labels and [r[0] for r in aht_rows] == labels,
         'Missing or misordered SC8/AHT20 monitor reports; see monitor.log')
    sensor = {r[0]: r[1:] for r in sc8_rows}
    aht = {r[0]: r[1:] for r in aht_rows}
    results, native_edit, fixture, timings = [], None, None, []
    at_uart3_line_start = True
    for phase, start, end, _settle in timeline(phases):
        name = phase.name
        if phase.fixture:
            fixture = phase.fixture
        local = uart_path(out, name, 'local').read_bytes()
        ble = uart_path(out, name, 'ble').read_bytes()
        result = {'name': name, 'usart1': uart_path(out, name, 'local').name,
                  'usart3': uart_path(out, name, 'ble').name, 'guest_window_ms': [start, end]}
        # Explicit checkpoints bracket the first five deadlines. Each of the
        # two long lease checkpoints spans twelve muted periodic samples.
        count = phase.sample_count if phase.sample_count is not None else int(phase.readings is not None)
        fail(phase.readings in (None, fixture), f'{name}: test fixture and expected readings disagree')
        result['sc8'] = sc8.verify_bus(name, sensor[name], '-'.join([sc8.REQUEST] * count),
                                      '-'.join([sc8.SAMPLE] * count), (0,) * count)
        fail(all(int(event['usart2_cr1'], 16) & 0x20 for event in result['sc8']['serial']),
             f'{name}: SC8 sample was not read via the official interrupt-mode UART')
        aht_events = (() if phase.readings is None else (base.STATUS, base.TRIGGER, base.BUSY, FIXTURES[phase.readings]))
        result['aht20'] = acceptance.verify_aht_bus(fail, name, aht[name], aht_events * count)
        if phase.sequence is not None:
            result['telemetry'] = verify_wire(phase, local, ble, needs_separator=not at_uart3_line_start)
            timings.append((phase.deadline, result['telemetry']['elapsed_ms']))
        else:
            if phase == BOOT:
                acceptance.verify_standard_boot(sc8, out, sensor, aht)
                fail(not ble, f'{name}: disabled UART3 leaked boot/prompt bytes: {ble!r}')
            elif name == 'device-registration':
                result['registers'] = verify_uart3(monitor)
                body = acceptance.command_body(fail, local, name, base.PROMPT, command='list device')
                fail(len(re.findall(r'^uart3 +Character Device +\d+ *$', body, re.M)) == 1 and not ble,
                     f'{name}: uart3 missing from live RT-Thread device table or mirrored output: {body!r}, {ble!r}')
            elif name in ('local-console-route-fixed', 'remote-console-route-fixed'):
                accepted, other = (local, ble) if phase.source == 'local' else (ble, local)
                body = acceptance.command_body(fail, accepted, name, base.PROMPT, command=phase.rx[:-1].decode('ascii'))
                fail(body.startswith('console: fixed routes;') and not other,
                     f'{name}: console routing changed or output leaked: {local!r}, {ble!r}')
            elif name.startswith('ble-disabled-') or name == 'ble-armed-before-claim':
                fail(not local and not ble, f'{name}: inactive UART3 bytes reached the shell: {local!r}, {ble!r}')
            elif name in ('local-native-edit', 'local-shell-after-preemption', 'local-shell-after-expiry'):
                native_edit = b'cleax\b \br\r\n\x1b[2J\x1b[H' + base.PROMPT
                fail(local == native_edit and not ble, f'{name}: wrong native FinSH edit/ANSI/prompt bytes: {local!r}, {ble!r}')
            elif name in ('local-authorize-ble', 'local-rearm-ble',
                          'local-arm-for-unclaimed-expiry', 'local-arm-for-owned-expiry'):
                body = acceptance.command_body(fail, local, name, base.PROMPT, command='ble msh on')
                fail(re.search(r'^ble: MSH armed .*Ctrl\+\].*\n$', body) is not None and not ble,
                     f'{name}: arm reply did not remain on local MSH: {local!r}, {ble!r}')
            elif name in ('remote-claim-ble', 'remote-reclaim-ble', 'remote-claim-before-expiry'):
                fail(not local and ble == b'\r\n' + base.PROMPT,
                     f'{name}: claim must return a fresh native prompt on UART3 only: {local!r}, {ble!r}')
            elif name == 'remote-native-edit-partial':
                fail(not local and ble == b'cleax\b \b', f'{name}: expected raw BLE echo alone while still editing: {local!r}, {ble!r}')
            elif name == 'remote-native-edit-complete':
                previous = uart_path(out, 'remote-native-edit-partial', 'ble').read_bytes()
                fail(not local and previous + ble == native_edit,
                     f'{name}: UART3 edited command, raw ANSI or prompt differ from native USART1: {local!r}, {previous + ble!r}')
            elif name in ('remote-command-before-preemption', 'remote-partial-before-expiry'):
                fail(not local and ble == AIR_STATUS[:-1],
                     f'{name}: expected raw BLE echo without dispatch for the partial command: {local!r}, {ble!r}')
            elif name == 'local-preempt-ble':
                fail(local == b'\r\n' + base.PROMPT and not ble,
                     f'{name}: local Ctrl+C must revoke UART3 ownership and return a fresh local prompt: {local!r}, {ble!r}')
            elif name == 'owned-window-expires':
                fail(local == b'\r\n' + base.PROMPT and not ble,
                     f'{name}: expiry must reclaim the shell without local input: {local!r}, {ble!r}')
            elif name == 'remote-close-ble':
                fail(local == b'\r\n' + base.PROMPT and ble == b'ble msh off\r\nble: MSH closed\r\n',
                     f'{name}: expected closed response on UART3 and clean prompt on USART1: {local!r}, {ble!r}')
            elif name == 'remote-rearm-denied':
                body = acceptance.command_body(fail, ble, name, base.PROMPT, command='ble msh on')
                fail(body.startswith('ble: arm from the local console only\n') and not local,
                     f'{name}: UART3 owner was not denied an extension: {local!r}, {ble!r}')
            elif name in (REMOTE_AIR_PHASE, 'local-air-status-default', 'local-air-status-disabled'):
                verify_status(name, phase, local, ble, enabled=name == REMOTE_AIR_PHASE)
            elif name in ('local-air-enable', 'local-air-reenable', 'local-air-disable', 'local-air-disable-final'):
                verify_status(name, phase, local, ble, enabled=phase.rx == b'air ble enable\r')
            elif name == 'retired-air-send':
                body = acceptance.command_body(fail, local, name, base.PROMPT, command='air send')
                fail(not ble and body.startswith('air: unknown subcommand\n') and 'Usage: air' in body,
                     f'{name}: old air send did not return usage on USART1 only: {local!r}, {ble!r}')
            elif name in ('plain-air-on-demand', 'sensor-on-demand'):
                fail(not ble, f'{name}: on-demand output leaked to UART3: {ble!r}')
                body = acceptance.command_body(fail, local, name, base.PROMPT, command=phase.rx[:-1].decode())
                if name == 'plain-air-on-demand':
                    acceptance.verify_dashboard(fail, body, name)
                else:
                    acceptance.verify_sensor_table(fail, body, name, ('22.64', '24.51', '522'), None)
            elif name == 'watch-initial':
                fail(not ble and local.startswith(b'air watch\r\n'), f'{name}: wrong watch echo or UART3 output')
                verify_watch_text(name, local, cached_failure=True)
            elif name in ('watch-periodic-sample-muted', 'watch-after-deadline'):
                fail(not ble, f'{name}: disabled telemetry leaked while watching: {ble!r}')
                if name == 'watch-after-deadline':
                    sample_output = uart_path(out, 'watch-periodic-sample-muted', 'local').read_bytes()
                    verify_watch_text(name, sample_output + local, cached_failure=False)
            elif name == 'watch-stop':
                fail(not ble and local == b'air: watch stopped\r\n' + base.PROMPT,
                     f'{name}: Ctrl+C did not stop watch and return the local prompt: {local!r}, {ble!r}')
            elif name in ('before-first-deadline', 'first-snapshot-muted', 'enable-does-not-replay',
                          'before-crc-failure', 'watch-before-next-deadline'):
                fail(not local and not ble, f'{name}: unexpected serial output: {local!r}, {ble!r}')
            else:
                raise ValueError(f'No assertion for phase {name}')
        if ble:
            at_uart3_line_start = ble.endswith(b'\n')
        results.append(result)
    if timings:
        offsets = [elapsed - deadline for deadline, elapsed in timings]
        fail(max(offsets) - min(offsets) <= 40,
             f'Periodic samples slipped off the fixed 5 s deadlines: {timings!r}')
    return results


def run(args):
    phases = ((BOOT, *FIRST_MUTED_SAMPLE, *ENABLED_TELEMETRY, *WATCH_AND_RECOVERY) if args.telemetry_only
              else (BOOT, *DISABLED_SHELL, *FIRST_MUTED_SAMPLE, *CLAIM_SHELL, *ENABLED_TELEMETRY,
                    *PREEMPT_SHELL, *WATCH_AND_RECOVERY, *REVOKE_SHELL))
    command_path, wire_bytes, command_sha = None, AIR_STATUS, None
    if args.remote_air_command_file:
        command_path = args.remote_air_command_file.resolve()
        with command_path.open('rb') as source:
            wire_bytes = source.read(len(AIR_STATUS) + 1)
        fail(wire_bytes == AIR_STATUS, f'{command_path}: expected exactly {AIR_STATUS!r} (claim is separate)')
        command_sha = hashlib.sha256(wire_bytes).hexdigest()
        phases = tuple(replace(phase, rx=wire_bytes) if phase.name == REMOTE_AIR_PHASE else phase for phase in phases)
    elf, renode = args.elf.resolve(), args.renode.resolve()
    fail(base.digest(elf) == args.expect_sha256, f'Unexpected ELF digest: {elf}')
    flash_kib, platform = PLATFORMS[args.profile]
    padding = air.flash_padding(elf, flash_kib=flash_kib)
    version = subprocess.check_output([str(renode), '--version'], text=True, timeout=15).strip()
    fail(version.splitlines() and version.splitlines()[0] == base.VERSION, f'Wrong Renode: {version!r}')
    inputs = {p: base.digest(p) for p in (Path(__file__).resolve(), AIR / 'run.py', AIR / 'acceptance.py',
              air.SC8_RUNNER, sc8.OLD / 'run_tests.py', sc8.OLD / 'blue-pill.repl', sc8.REPL,
              PLATFORMS['portable-64k'][1], *([platform] if flash_kib == 128 else []), *sc8.MODELS)}
    if args.out:
        out = args.out.resolve()
        out.mkdir(parents=True, exist_ok=False)
    else:
        root = HERE / 'out'
        root.mkdir(exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix='uart-' if args.interactive else 'ble-', dir=root))
    print(f'Evidence: {out}', flush=True)
    resc = out / 'run.resc'
    resc.write_text('\n'.join(script(elf, out, phases, args.profile, interactive=args.interactive)) + '\n', encoding='utf-8')
    invocation = [str(renode), '--disable-gui', '--console', '--plain', '--hide-analyzers',
                  '--config', str(out / 'renode.config'), '-e', f'include {base.monitor_path(resc)}']
    if args.interactive:
        print('In the Monitor: uart_connect sysbus.usart1. Run air ble enable or ble msh on locally.\n'
              'Escape twice returns to the Monitor; use uart_connect sysbus.usart3 and send Ctrl+] to claim.\n'
              'Escape twice and quit to exit Renode.', flush=True)
        subprocess.run(invocation, cwd=out, check=True)
        return
    invocation[-1] += '; quit'
    summary = dict(gate='dx32-uart3', scope='telemetry-only' if args.telemetry_only else 'telemetry and native MSH',
                   profile=args.profile, flash_kib=flash_kib, sram_kib=20, renode=version,
                   elf=str(elf), elf_sha256=args.expect_sha256, elf_zero_fill_spill=padding,
                   monitor_command=invocation, runner_command=[sys.executable, *sys.argv],
                   input_sha256={p.relative_to(base.ROOT).as_posix(): sha for p, sha in inputs.items()})
    snapshot = out / 'remote-air-command.bin'
    if command_path is not None:
        snapshot.write_bytes(wire_bytes)
        summary['remote_air_command'] = dict(source=str(command_path), snapshot=snapshot.name,
                                             sha256=command_sha, injected_phases=[REMOTE_AIR_PHASE])
    try:
        with (out / 'monitor.log').open('wb') as monitor:
            subprocess.run(invocation, cwd=out, stdin=subprocess.DEVNULL, stdout=monitor, stderr=subprocess.STDOUT,
                           timeout=300, check=True)
        fail(base.digest(elf) == args.expect_sha256 and all(base.digest(p) == sha for p, sha in inputs.items()),
             'ELF or simulator inputs changed while running')
        if command_path is not None:
            fail(base.digest(command_path) == base.digest(snapshot) == command_sha,
                 'Remote command source or snapshot changed while running')
        cases = verify(out, phases, padding)
        summary.update(verdict='PASS', tests_passed=len(cases), cases=cases)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        summary.update(verdict='FAIL', reason=str(exc))
        raise
    finally:
        summary['evidence_sha256'] = {p.name: base.digest(p) for p in
                                      (resc, out / 'monitor.log', snapshot, *sorted(out.glob('*.uart'))) if p.is_file()}
        (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(f'dx32-uart3: {len(cases)}/{len(phases)} PASS ({args.expect_sha256})')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--elf', type=Path, required=True)
    parser.add_argument('--expect-sha256', required=True)
    parser.add_argument('--renode', type=Path, default=base.TOOL)
    parser.add_argument('--out', type=Path, help='new evidence directory')
    parser.add_argument('--profile', choices=PLATFORMS, default='portable-64k')
    parser.add_argument('--remote-air-command-file', type=Path,
                        help='original ESP FFE1 write payload, exactly air ble status followed by CR; claim is separate')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--interactive', action='store_true', help='open native Renode Monitor for uart_connect')
    mode.add_argument('--telemetry-only', action='store_true', help='check sampler, telemetry, and watch without remote shell lease tests')
    args = parser.parse_args()
    if args.remote_air_command_file and (args.interactive or args.telemetry_only):
        parser.error('--remote-air-command-file requires the full automated gate')
    if not re.fullmatch('[0-9a-f]{64}', args.expect_sha256):
        parser.error('--expect-sha256 must be a lowercase 64-digit SHA-256')
    try:
        run(args)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
