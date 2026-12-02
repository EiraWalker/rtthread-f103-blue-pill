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
WIRE = {
    'ready': b'@AIR {"v":1,"temp_centi":2264,"rh_centi":2451,"co2_ppm":522}\n',
    'bad-crc': b'@AIR {"v":1,"temp_centi":null,"rh_centi":null,"co2_ppm":522}\n',
    'co2-silent': b'@AIR {"v":1,"temp_centi":2264,"rh_centi":2451,"co2_ppm":null}\n',
    'both-invalid': b'@AIR {"v":1,"temp_centi":null,"rh_centi":null,"co2_ppm":null}\n',
    'cold': b'@AIR {"v":1,"temp_centi":-1250,"rh_centi":7500,"co2_ppm":522}\n',
}
PROFILES = {
    'ready': ('ready', 0, base.WARM), 'bad-crc': ('bad-crc', 0, base.BAD_CRC),
    'co2-silent': ('ready', 3, base.WARM), 'both-invalid': ('bad-crc', 3, base.BAD_CRC),
    'cold': ('cold', 0, base.COLD),
}
EDIT_PART = b'cleax\x08'
EDIT_END = b'r\r'
ALLOW = b'ble msh on\r'
CLAIM = b'\x1d'
AIR_SEND = b'air send\r'
AIR_SENT = b'air: uart3 write complete (no BLE delivery ACK)\r\n'
REMOTE_AIR_PHASES = frozenset(('remote-air-send', 'remote-air-send-partial-null'))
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
    settled: str = '0.250'
    profile: str | None = None


TELEMETRY = (
    Phase('local-air-send', rx=AIR_SEND, profile='ready'),
    Phase('local-air-send-aht-failure', rx=AIR_SEND, profile='bad-crc'),
    Phase('local-air-send-co2-failure', rx=AIR_SEND, settled='1.250', profile='co2-silent'),
    Phase('local-air-send-both-fail', rx=AIR_SEND, settled='1.250', profile='both-invalid'),
    Phase('local-air-send-recovery', rx=AIR_SEND, profile='cold'),
)
DISABLED_SHELL = (
    # Try claim, unauthorized enable and a command that would produce sensor
    # traffic at the first boot prompt, before sending anything to USART1.
    Phase('ble-disabled-on-boot', 'ble', CLAIM + ALLOW + AIR_SEND),
    Phase('device-registration', rx=b'list device\r'),
    Phase('local-console-route-fixed', rx=b'console set uart3\r'),
    Phase('local-native-edit', rx=EDIT_PART + EDIT_END),
    Phase('ble-disabled-partial-input', 'ble', b'untrusted'),
)
AUTHORIZED_SHELL = (
    Phase('local-authorize-ble', rx=ALLOW),
    Phase('ble-armed-before-claim', 'ble', AIR_SEND),
    Phase('remote-claim-ble', 'ble', CLAIM),
    Phase('remote-console-route-fixed', 'ble', b'console set uart1\r'),
    Phase('remote-native-edit-partial', 'ble', EDIT_PART),
    Phase('remote-native-edit-complete', 'ble', EDIT_END),
    Phase('remote-air-send', 'ble', AIR_SEND, profile='ready'),
    Phase('remote-air-send-partial-null', 'ble', AIR_SEND, profile='bad-crc'),
    Phase('remote-command-before-preemption', 'ble', AIR_SEND[:-1]),
    Phase('local-preempt-ble', rx=b'\x03'),
    Phase('ble-disabled-after-preemption', 'ble', b'\r' + CLAIM + AIR_SEND),
    Phase('local-shell-after-preemption', rx=EDIT_PART + EDIT_END),
    Phase('local-rearm-ble', rx=ALLOW),
    Phase('remote-reclaim-ble', 'ble', CLAIM),
    Phase('remote-rearm-denied', 'ble', ALLOW),
    Phase('remote-close-ble', 'ble', b'ble msh off\r'),
    Phase('ble-disabled-after-close', 'ble', CLAIM + AIR_SEND),
    Phase('local-arm-for-unclaimed-expiry', rx=ALLOW, settled='60.250'),
    Phase('ble-disabled-after-unclaimed-expiry', 'ble', CLAIM + AIR_SEND),
    Phase('local-arm-for-owned-expiry', rx=ALLOW),
    Phase('remote-claim-before-expiry', 'ble', CLAIM),
    Phase('remote-partial-before-expiry', 'ble', AIR_SEND[:-1], settled='59.000'),
    Phase('owned-window-expires', settled='1.000'),
    Phase('ble-disabled-after-owned-expiry', 'ble', b'\r' + CLAIM + AIR_SEND),
    Phase('local-shell-after-expiry', rx=EDIT_PART + EDIT_END),
)
BOOT = Phase('boot')


def uart_path(out, phase, route):
    return out / (f'{phase}.uart' if route == 'local' else f'{phase}.ble.uart')


def advance(seconds):
    return f'emulation RunFor "{seconds}"'


def script(elf, out, phases, profile, *, interactive=False):
    flash_kib, platform = PLATFORMS[profile]
    lines = sc8.machine(elf, 'release', log_level=3 if interactive else 1,
                        platform=platform, flash_kib=flash_kib)
    if interactive:
        return lines + ['start']
    for phase in phases:
        if phase.profile:
            aht, mode, _frame = PROFILES[phase.profile]
            lines += [f'sysbus.gpioPortB SetScenario "{aht}"', f'sysbus WriteDoubleWord 0x60000020 {mode}']
        lines += [f'sysbus.sc8Peer Observe "{phase.name}"', f'sysbus.gpioPortB Observe "{phase.name}"']
        backends = {uart: base.monitor_path(uart_path(out, phase.name, route)) for route, uart in PORT.items()}
        lines += [f'{uart} CreateFileBackend {path} true' for uart, path in backends.items()]
        for char in phase.rx:
            lines += [f'{PORT[phase.source]} WriteChar 0x{char:02x}', advance('0.002')]
        lines += [advance(phase.settled)]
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


def verify_wire(phase, local, ble):
    expected = WIRE[phase.profile]
    echo = b'air send\r\n'
    if phase.source == 'local':
        body = acceptance.command_body(fail, local, phase.name, base.PROMPT, command='air send')
        fail(local == echo + AIR_SENT + base.PROMPT,
             f'{phase.name}: missing local write acknowledgement or unexpected local output: {body!r}')
        fail(ble == expected, f'{phase.name}: expected exactly one LF-terminated USART3 frame {expected!r}, got {ble!r}')
    else:
        fail(not local, f'{phase.name}: remote MSH output leaked to local USART1: {local!r}')
        fail(ble == echo + expected + AIR_SENT + base.PROMPT,
             f'{phase.name}: expected native echo, exact LF-terminated record, write acknowledgement, then prompt: {ble!r}')
    return expected.decode('ascii')


def verify(out, phases, padding):
    monitor = acceptance.check_monitor(sc8, out, padding, ble_uart=True)
    labels = [phase.name for phase in phases]
    sc8_rows, aht_rows = sc8.SC8_REPORT.findall(monitor), sc8.AHT_REPORT.findall(monitor)
    fail([r[0] for r in sc8_rows] == labels and [r[0] for r in aht_rows] == labels,
         'Missing or misordered SC8/AHT20 monitor reports; see monitor.log')
    sensor = {r[0]: r[1:] for r in sc8_rows}
    aht = {r[0]: r[1:] for r in aht_rows}
    # Keep the primary RED on the air send behavior, not on an unregistered
    # USART3 in the pre-feature ELF. Its boot and peer preflight still run.
    results, native_edit = [], None
    for phase in phases:
        name = phase.name
        local = uart_path(out, name, 'local').read_bytes()
        ble = uart_path(out, name, 'ble').read_bytes()
        result = {'name': name, 'usart1': uart_path(out, name, 'local').name,
                  'usart3': uart_path(out, name, 'ble').name}
        if phase.profile:
            result['telemetry_line'] = verify_wire(phase, local, ble)
            _aht, mode, frame = PROFILES[phase.profile]
            result['sc8'] = sc8.verify_bus(name, sensor[name], sc8.REQUEST, sc8.SAMPLE if mode == 0 else '', (mode,))
            fail(all(int(event['usart2_cr1'], 16) & 0x20 for event in result['sc8']['serial']),
                 f'{name}: SC8 sample was not read via the official interrupt-mode UART')
            result['aht20'] = acceptance.verify_aht_bus(fail, name, aht[name], (base.STATUS, base.TRIGGER, base.BUSY, frame))
        else:
            result['sc8'] = sc8.verify_bus(name, sensor[name], '', '', ())
            result['aht20'] = acceptance.verify_aht_bus(fail, name, aht[name], ())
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
                fail(not local and ble == AIR_SEND[:-1],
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
            else:
                raise ValueError(f'No assertion for phase {name}')
        results.append(result)
    return results


def run(args):
    phases = ((BOOT, *TELEMETRY) if args.telemetry_only
              else (BOOT, *DISABLED_SHELL, *TELEMETRY, *AUTHORIZED_SHELL))
    command_path, wire_bytes, command_sha = None, AIR_SEND, None
    if args.remote_air_command_file:
        command_path = args.remote_air_command_file.resolve()
        with command_path.open('rb') as source:
            wire_bytes = source.read(len(AIR_SEND) + 1)
        fail(wire_bytes == AIR_SEND, f'{command_path}: expected exactly {AIR_SEND!r} (claim is separate)')
        command_sha = hashlib.sha256(wire_bytes).hexdigest()
        phases = tuple(replace(phase, rx=wire_bytes) if phase.name in REMOTE_AIR_PHASES else phase for phase in phases)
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
        print('In the Monitor: uart_connect sysbus.usart1. Run air send or ble msh on locally.\n'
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
                                             sha256=command_sha, injected_phases=sorted(REMOTE_AIR_PHASES))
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
                        help='original ESP FFE1 write payload, exactly air send followed by CR; claim is separate')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--interactive', action='store_true', help='open native Renode Monitor for uart_connect')
    mode.add_argument('--telemetry-only', action='store_true', help='check local air send -> UART3 only; useful for historical RED without a USART3 driver')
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
