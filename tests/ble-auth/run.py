#!/usr/bin/env python3
"""Exercise the exact Blue Pill ELF via Renode UARTs and a deterministic PSK peer."""
import argparse
import hashlib
import hmac
import json
from pathlib import Path
import re
import subprocess
import sys

from protocol_vectors import exchange as peer_exchange, frame, mac

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'tests/renode-air'))
import acceptance
import run as air

sc8, base = air.sc8, air.base
KEY = bytes(range(1, 33))  # public, synthetic only
UID = bytes(range(0x10, 0x1c))
ECHO_BURST = b'version 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrst'
DX32_DISCONNECT = b'AT+DSCET=1\r\n'
SHELL_CLOSE = b'ble disconnect\r\nble: session closed\r\n'
DX32_REPORT = re.compile(r'^DX32_REPORT (\S+) command=([01]) pb4_start=([01]) '
                         r'pb4_end=([01]) reply_bytes=(\d+)$', re.M)
PB4_REGS = (0x40010c00, 0x40010c0c)  # STM32F103 GPIOB CRL and ODR
PB4_PIN = 20  # GET_PIN(B, 4): (GPIOB - GPIOA) / 0x400 * 16 + 4


def exchange(boot, serial, nc):
    ns = boot.to_bytes(8, 'big') + serial.to_bytes(8, 'big')
    return peer_exchange(KEY, UID, nc, ns)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def load_frames(data, key, seq=1):
    payloads = []
    while data:
        require(data[:3] == bytes((0xb7, 1, 0x11)), 'invalid S2C header')
        size = 5 + int.from_bytes(data[3:5], 'big')
        packet, data = data[:size], data[size:]
        require(len(packet) == size and 30 <= size <= 93, 'invalid S2C length')
        require(int.from_bytes(packet[5:13], 'big') == seq, 'unexpected S2C sequence')
        require(hmac.compare_digest(packet[-16:], mac(key, packet[:-16])[:16]), 'bad S2C tag')
        payloads.append(packet[13:-16])
        seq += 1
    return payloads


def auth_machine(elf, out):
    platform = out / 'auth.repl'
    repl = (ROOT / 'tests/renode/blue-pill.repl').read_text()
    repl = repl.replace('size: 0x10000', 'size: 0x20000', 1)
    repl = repl.replace('flashInterface: Memory.ArrayMemory @ sysbus 0x40022000\n    size: 0x24',
                        'flashInterface: Miscellaneous.BluePillAuthFlash @ sysbus <0x40022000, +0x24>')
    repl += '\ngpioPortB:\n    BleLink -> exti@4\n\nuid: Memory.ArrayMemory @ sysbus 0x1ffff7e8\n    size: 0xc\n'
    for rel in ('tests/renode-sc8/blue-pill-sc8.repl', 'tests/renode-ble/blue-pill-ble.repl'):
        repl += '\n' + '\n'.join((ROOT / rel).read_text().splitlines()[1:])
    repl += ('\n\ndx32Peer: UART.Dx32DisconnectPeer @ sysbus <0x60000040, +0x4>\n'
             '    usart: usart3\n    port: gpioPortB\n')
    platform.write_text(repl, encoding='ascii')
    script = ['include ' + base.monitor_path(HERE / 'BluePillAuthFlash.cs')]
    script += sc8.machine(elf, 'release', platform=platform, flash_kib=128)
    script.insert(next(i for i, cmd in enumerate(script) if cmd.startswith('mach create')),
                  'include ' + base.monitor_path(HERE / 'Dx32DisconnectPeer.cs'))
    script += ['sysbus.flashInterface BlankJournal']
    for i in range(0, 12, 4):
        script += [f'sysbus WriteDoubleWord {0x1ffff7e8 + i:#x} {int.from_bytes(UID[i:i+4], "little"):#x}']
    script += air.fixture_commands('ready')
    return script


def delay(s):
    return f'emulation RunFor "{s}"'


def inp(port, data):
    return [cmd for byte in data for cmd in (f'sysbus.usart{port} WriteChar {byte:#04x}', delay('0.002'))]


def capture_phase(script, out, name, *steps):
    paths = [out / f'{name}.uart', out / f'{name}.ble.uart']
    script.extend(f'sysbus.usart{port} CreateFileBackend {base.monitor_path(path)} true' for port, path in zip((1, 3), paths))
    script.extend(steps)
    script.extend(f'sysbus.usart{port} CloseFileBackend {base.monitor_path(path)}' for port, path in zip((1, 3), paths))


def link_levels(active_low):
    return (f'sysbus.gpioPortB SetBleLink {str(level).lower()}' for level in (not active_low, active_low))


def build_script(elf, out, active_low=False):
    script = auth_machine(elf, out)

    def phase(name, *steps):
        capture_phase(script, out, name, *steps)

    def pb4_regs(stage):
        return [f'echo "PB4_{stage}_BEGIN"', *(f'sysbus ReadDoubleWord {reg:#010x}' for reg in PB4_REGS),
                f'echo "PB4_{stage}_END"']

    a = exchange(2, 1, bytes(range(0x20, 0x30)))
    b = exchange(2, 2, bytes(range(0x30, 0x40)))
    c = exchange(3, 1, bytes(range(0x40, 0x50)))
    abandoned = exchange(3, 2, bytes(range(0x50, 0x60)))
    retry = exchange(3, 3, bytes(range(0x60, 0x70)))
    after_timeout = exchange(3, 4, bytes(range(0x70, 0x80)))
    after_close = exchange(3, 5, bytes(range(0x80, 0x90)))
    up, down = link_levels(active_low)
    phase('boot', down, delay('0.300'))
    phase('legacy-rejected', *inp(1, b'ble msh on\r'), delay('0.100'), up, delay('0.025'),
          *inp(3, b'\x1dhelp\r' + a[0]), delay('0.100'))
    phase('provision', *inp(1, b'ble key set\r'), delay('0.025'), *inp(1, KEY.hex().encode() + b'\r'),
          delay('0.200'), *inp(1, b'ble msh enable\r'), delay('0.200'))
    phase('challenge', *inp(3, a[0]), delay('0.100'))
    phase('proof', *inp(3, a[2]), delay('0.200'))
    phase('shell', *inp(3, frame(0x10, 1, b'version\r', a[4])), delay('0.250'))
    phase('remote-key-rejected', *inp(3, frame(0x10, 2, b'ble key set\r', a[4])), delay('0.200'))
    phase('duplicate-rejected', *inp(3, frame(0x10, 2, b'ble key set\r', a[4])), delay('0.200'))
    phase('reconnect-challenge', down, delay('0.025'), up, delay('1.125'), *inp(3, b'\x1d' + b[0]), delay('0.120'))
    phase('old-proof-rejected', *inp(3, a[2]), delay('1.200'))
    phase('reboot', down, delay('0.025'), 'machine Reset', down, 'sysbus.cpu VectorTableOffset 0x08000000',
          'sysbus WriteDoubleWord 0x40010800 0x44444444', delay('0.35'), *inp(1, b'ble key status\r'), delay('0.180'))
    phase('restart-challenge', up, delay('0.030'), *inp(3, c[0]), delay('0.120'))
    phase('restart-proof', *inp(3, c[2]), delay('0.170'))
    phase('disconnect', down, delay('0.030'), *inp(3, b'\x1dhelp\r'), delay('0.050'), *inp(1, b'help\r'), delay('0.170'))
    phase('telemetry-disconnected', *inp(1, b'air ble enable\r'), delay('5.500'))
    phase('telemetry-connected-no-auth', up, delay('5.500'))
    phase('stack-watermarks', *inp(1, b'ps\r'), delay('0.250'))
    phase('cancel-local-provisioning', down, delay('0.035'), *inp(1, b'ble key set\r'), delay('0.040'),
          *inp(1, b'y\r'), delay('0.040'),
          *inp(1, KEY.hex().encode()[:32]), *inp(1, b'\x03'), delay('0.240'),
          *inp(1, KEY.hex().encode()[32:] + b'\r'), delay('0.080'),
          *inp(1, b'ble key status\r'), delay('0.200'))
    phase('abandoned-handshake', *inp(1, b'air ble disable\r'), delay('0.100'), up, delay('0.040'),
          *inp(3, abandoned[0]), delay('5.150'), *inp(1, b'ble auth status\r'), delay('0.140'))
    phase('retry-after-cooldown', delay('1.150'), *inp(3, retry[0]), delay('0.110'),
          *inp(3, retry[2]), delay('0.210'))
    # The UART still receives paced wire bytes; one authenticated packet releases
    # the whole printable burst to FinSH, which echoes one character per write.
    phase('finsh-echo', *inp(3, frame(0x10, 1, ECHO_BURST, retry[4])), delay('0.170'))
    phase('finsh-enter', *inp(3, frame(0x10, 2, b'\r', retry[4])), delay('0.200'))
    # Run the timeout first so its deliberate link cycle gives even a RED ELF
    # a fresh authenticated session for the command-triggered success probe.
    phase('disconnect-timeout', 'sysbus.dx32Peer Arm "hold" false',
          *inp(3, frame(0x10, 3, b'ble disconnect\r', retry[4])), delay('1.500'), 'sysbus.dx32Peer Report')
    phase('timeout-closed-session', *inp(3, frame(0x10, 4, b'help\r', retry[4])), delay('0.100'),
          *inp(1, b'help\r'), delay('0.170'))
    phase('timeout-telemetry', *inp(1, b'air ble enable\r'), delay('5.500'))
    phase('quiet-before-timeout-cycle', *inp(1, b'air ble disable\r'), delay('0.100'))
    phase('after-timeout-reconnect', down, delay('0.035'), up, delay('0.035'),
          *inp(3, after_timeout[0]), delay('0.110'), *inp(3, after_timeout[2]), delay('0.200'),
          *inp(3, frame(0x10, 1, b'version\r', after_timeout[4])), delay('0.200'))
    phase('explicit-disconnect', 'sysbus.dx32Peer Arm "drop" true',
          *inp(3, frame(0x10, 2, b'ble disconnect\r', after_timeout[4])), delay('1.500'), 'sysbus.dx32Peer Report')
    phase('closed-session', *inp(3, frame(0x10, 3, b'help\r', after_timeout[4])), delay('0.100'),
          *inp(1, b'help\r'), delay('0.170'))
    # No monitor-forced link drop: only the peer's command-triggered PB4 edge can precede this reconnect.
    phase('after-explicit-reconnect', up, delay('0.035'),
          *inp(3, after_close[0]), delay('0.110'), *inp(3, after_close[2]), delay('0.200'),
          *inp(3, frame(0x10, 1, b'version\r', after_close[4])), delay('0.200'))
    # First wake the local console (which consumes the preemption byte), then
    # issue the same command locally to check the operator-facing diagnostic.
    phase('local-timeout', *inp(1, b'\r'), delay('0.100'), 'sysbus.dx32Peer Arm "local-hold" false',
          *inp(1, b'ble disconnect\r'), delay('1.500'), 'sysbus.dx32Peer Report')
    phase('local-disconnect', 'sysbus.dx32Peer Arm "local-drop" true',
          *inp(1, b'ble disconnect\r'), delay('0.500'), 'sysbus.dx32Peer Report')
    # Until this point the disconnect/reconnect scenario is unaffected even
    # on an unprotected ELF. Only the trusted UART1 sends GPIO commands.
    write_level = b'low' if active_low else b'high'  # opposite the required idle bias
    phase('pb4-reservation', up, delay('0.035'), *inp(1, b'pin num PB.4\r'), delay('0.075'),
          *pb4_regs('BEFORE'), *inp(1, f'pin write {PB4_PIN} '.encode() + write_level + b'\r'),
          delay('0.075'), *pb4_regs('AFTER_WRITE'), *inp(1, b'pin mode PB.4 output\r'),
          delay('0.075'), *pb4_regs('AFTER_MODE'), *inp(1, b'pin read PB.4\r'), delay('0.075'),
          down, delay('0.035'), *inp(1, f'pin read {PB4_PIN}\r'.encode()), delay('0.075'))
    return script, (a, b, c, abandoned, retry, after_close, after_timeout)


def check_pb4(monitor, local, remote, active_low):
    expected = dict(crl_nibble=8, odr_bit=int(active_low))
    observed, failures = {}, []
    for stage in ('BEFORE', 'AFTER_WRITE', 'AFTER_MODE'):
        match = re.search(rf'^PB4_{stage}_BEGIN\n(.*?)^PB4_{stage}_END$', monitor, re.M | re.S)
        words = re.findall(r'^0x[0-9a-fA-F]{8}$', match[1], re.M) if match else []
        require(len(words) == len(PB4_REGS), f'PB4 {stage}: missing GPIOB register readback')
        crl, odr = (int(word, 16) for word in words)
        observed[stage.lower()] = dict(crl_nibble=(crl >> 16) & 0xf, odr_bit=(odr >> 4) & 1)
        if observed[stage.lower()] != expected:
            failures.append(f'PB4 {stage}: expected {expected}, got {observed[stage.lower()]}')
    connected, disconnected = (b'low', b'high') if active_low else (b'high', b'low')
    pin_read = f'pin[{PB4_PIN}] = '.encode()
    require(f'PB.4 : {PB4_PIN}\r\n'.encode() in local, 'PB4 name did not resolve to the expected pin number')
    require(re.findall(rb'(?m)^' + re.escape(pin_read) + rb'(high|low)\r$', local) == [connected, disconnected],
            f'PB4 did not report both radio levels over UART1 after the attempts: {local!r}')
    require(not remote and local.endswith(base.PROMPT), 'PB4 probe did not remain on the trusted local shell')
    return observed, failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('elf', 'renode', 'out'):
        parser.add_argument('--' + arg, type=Path, required=True)
    parser.add_argument('--expect-sha256', required=True)
    parser.add_argument('--pb4-active-low', action='store_true', help='model inverted wiring at STM32 PB4')
    parser.add_argument('--require-async-aggregation', action='store_true',
                        help='fail if the FinSH echo burst is sent as one authenticated frame per byte')
    parser.add_argument('--session-idle-ms', type=int, metavar='MS',
                        help='run only session idle acceptance against this configured timeout '
                             '(0 for disabled; otherwise at least 6000 for the 5 s dashboard period)')
    parser.add_argument('--session-idle-nm', type=Path, metavar='NM',
                        help='with --session-idle-ms 0, resolve rt_tick from the verified ELF to advance the quiet wait')
    args = parser.parse_args()
    if args.session_idle_nm and args.session_idle_ms != 0:
        parser.error('--session-idle-nm requires --session-idle-ms 0')
    if args.session_idle_ms is not None:
        if args.session_idle_ms != 0 and args.session_idle_ms < 6000:
            parser.error('--session-idle-ms must be 0 or at least 6000')
        if args.require_async_aggregation:
            parser.error('--session-idle-ms cannot be combined with --require-async-aggregation')
    elf, out = args.elf.resolve(), args.out.resolve()
    sha = hashlib.sha256(elf.read_bytes()).hexdigest()
    if sha != args.expect_sha256:
        parser.error('ELF SHA-256 does not match --expect-sha256')
    padding = air.flash_padding(elf, flash_kib=128)
    if args.session_idle_ms is not None:
        import session_idle
        return 0 if session_idle.run(sys.modules[__name__], elf, out, args, sha, padding) else 1
    out.mkdir(parents=True)
    script, (a, b, c, abandoned, retry, after_close, after_timeout) = build_script(elf, out, args.pb4_active_low)
    program = out / 'run.resc'
    program.write_text('\n'.join(script) + '\n', encoding='utf-8')
    with (out / 'monitor.log').open('wb') as log:
        subprocess.run([str(args.renode.resolve()), '--disable-gui', '--console', '--plain', '--hide-analyzers',
                        '--config', str(out / 'renode.config'), '-e', f'include {base.monitor_path(program)}; quit'],
                       cwd=out, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=215, check=True)
    monitor = acceptance.check_monitor(sc8, out, padding, ble_uart=True)
    require('No such command or device:' not in monitor, 'Renode monitor could not find a command/device')
    local = lambda phase: (out / (phase + '.uart')).read_bytes()
    ble = lambda phase: (out / (phase + '.ble.uart')).read_bytes()
    for capture in out.glob('*.uart'):
        if not capture.name.endswith('.ble.uart'):
            require(b'assertion failed at function:' not in capture.read_bytes(),
                    f'RT-Thread assertion in {capture.name}')
    require(base.PROMPT in local('boot'), 'local prompt missing at boot')
    require(b'BLE shell commands:' in local('legacy-rejected') and b'ble: command failed' in local('legacy-rejected')
            and not ble('legacy-rejected'),
            'legacy BLE admission was not rejected')
    require(local('provision').count(b'configuration saved') == 2, 'local provisioning did not persist both settings')
    require(KEY.hex().encode() not in local('provision') and not ble('provision'), 'provisioning leaked to output')
    require(ble('challenge') == a[1], 'initial wire challenge differs from peer')
    require(ble('proof').startswith(a[3]), 'initial DONE differs from peer')
    require(ble('restart-challenge') == c[1], 'restart wire challenge differs from peer')
    require(ble('restart-proof').startswith(c[3]), 'restart DONE differs from peer')
    joined = ble('proof')[len(a[3]):] + ble('shell') + ble('remote-key-rejected')
    decoded = b''.join(load_frames(joined, a[5])); (out / 'authenticated-msh.txt').write_bytes(decoded)
    require(base.PROMPT in decoded and b'version\r\n' in decoded and b'RT-Thread' in decoded,
            'authenticated native prompt or reply missing')
    require(b'ble: key set requires USB/UART for secure provisioning' in decoded and b'(hidden)' not in decoded,
            'remote key set was not rejected before hidden input')
    require(not ble('duplicate-rejected') and not ble('old-proof-rejected'), 'stale traffic produced BLE output')
    require(ble('reconnect-challenge') == b[1], 'reconnect wire challenge differs from peer')
    require(b'ble: key configured' in local('reboot'), 'stored key missing after reset')
    require(b'RT-Thread shell commands:' in local('disconnect') and not ble('disconnect'),
            'disconnect failed to restore local shell ownership')
    require(not ble('telemetry-disconnected'), 'telemetry was forwarded while disconnected')
    cancelled = local('cancel-local-provisioning')
    require(b'(hidden)' in cancelled and b'ble: key configured' in cancelled,
            'cancelled provisioning did not return to a working local console')
    require(all(part not in cancelled for part in (KEY.hex().encode()[:32], KEY.hex().encode()[32:]))
            and not ble('cancel-local-provisioning'), 'cancelled provisioning leaked to output')
    require(ble('abandoned-handshake') == abandoned[1] and b'auth failed' in local('abandoned-handshake'),
            'abandoned handshake did not expire')
    recovery = ble('retry-after-cooldown')
    expected = retry[1] + retry[3]
    require(recovery.startswith(expected), 'fresh handshake did not recover after cooldown')
    prompt_payloads = load_frames(recovery[len(expected):], retry[5])
    require(base.PROMPT in b''.join(prompt_payloads), 'native prompt missing after cooldown')
    seq = len(prompt_payloads) + 1
    echo_payloads = load_frames(ble('finsh-echo'), retry[5], seq)
    require(b''.join(echo_payloads) == ECHO_BURST, 'FinSH echo burst changed, reordered, or missing')
    echo_payload_lengths = [len(payload) for payload in echo_payloads]
    seq += len(echo_payloads)
    enter_payloads = load_frames(ble('finsh-enter'), retry[5], seq)
    entered = b''.join(enter_payloads)
    require(entered.startswith(b'\r\n') and b'RT-Thread' in entered and entered.endswith(base.PROMPT),
            'FinSH did not preserve CRLF, execute the echoed line, and return to its prompt')
    seq += len(enter_payloads)
    peer_reports = DX32_REPORT.findall(monitor)
    require([row[0] for row in peer_reports] == ['hold', 'drop', 'local-hold', 'local-drop'],
            'missing or misordered DX32 peer reports')
    dx32_errors = []
    connected_level, disconnected_level = ('0', '1') if args.pb4_active_low else ('1', '0')

    def check_disconnect(phase, peer, expected_pb4, *, key=None, seq=1):
        framed, command, trailing = ble(phase).partition(DX32_DISCONNECT)
        payloads = load_frames(framed, key, seq) if key is not None else []
        require(b''.join(payloads) == SHELL_CLOSE if key is not None else not framed,
                f'{phase}: incomplete authenticated close reply before the module command')
        label, seen, initial, final, reply_bytes = peer
        if not command or trailing:
            detail = 'missing' if not command else f'extra bytes after it: {trailing.hex()}'
            dx32_errors.append(f'{phase}: expected exact UART3 tail {DX32_DISCONNECT!r}; {detail}')
        if (seen, initial, final, reply_bytes) != ('1', connected_level, expected_pb4, '4'):
            dx32_errors.append(f'{phase}: wrong DX32 observation {peer!r}')
        return dict(case=label, close_frames=len(payloads), close_wire_bytes=len(framed),
                    command_hex=command.hex(), pb4_start=int(initial), pb4_end=int(final),
                    peer_saw_command=bool(int(seen)), module_reply_bytes=int(reply_bytes))

    def check_local_handoff(phase):
        output = local(phase)
        require(not ble(phase) and b'RT-Thread shell commands:' in output and output.endswith(base.PROMPT),
                f'{phase}: old BLE shell was not blocked or local help/prompt did not return')

    def check_reconnect(phase, session):
        wire = ble(phase)
        expected = session[1] + session[3]
        if not wire.startswith(expected):
            dx32_errors.append(f'{phase}: fresh handshake differs from peer')
            return None
        payloads = load_frames(wire[len(expected):], session[5])
        text = b''.join(payloads)
        require(base.PROMPT in text and b'version\r\n' in text and b'RT-Thread' in text
                and text.endswith(base.PROMPT), f'{phase}: fresh native shell reply/prompt missing')
        return len(payloads) + 1

    hold = check_disconnect('disconnect-timeout', peer_reports[0], connected_level, key=retry[5], seq=seq)
    check_local_handoff('timeout-closed-session')
    timeout_telemetry = ble('timeout-telemetry')
    timeout_lines = timeout_telemetry.splitlines(keepends=True)
    require(timeout_lines and all(line.startswith(b'@AIR ') and line.endswith(b'\n') for line in timeout_lines),
            'disconnect-timeout: expected complete unauthenticated telemetry records and no shell/control bytes')
    timeout_records = [json.loads(line[5:]) for line in timeout_lines]
    require(all(rec['v'] == 2 and rec['co2_ppm'] == 522 for rec in timeout_records),
            'disconnect-timeout: telemetry values changed')
    seq = check_reconnect('after-timeout-reconnect', after_timeout)
    if seq is None:
        raise ValueError('; '.join(dx32_errors))
    drop = check_disconnect('explicit-disconnect', peer_reports[1], disconnected_level, key=after_timeout[5], seq=seq)
    require(b'ble: disconnect timed out' not in local('explicit-disconnect'), 'observed PB4 drop reported a timeout')
    check_local_handoff('closed-session')
    check_reconnect('after-explicit-reconnect', after_close)
    local_hold = check_disconnect('local-timeout', peer_reports[2], connected_level)
    if b'ble: disconnect timed out\r\n' not in local('local-timeout'):
        dx32_errors.append('local-timeout: missing `ble: disconnect timed out` while PB4 still indicates connected')
    require(local('local-timeout').endswith(base.PROMPT), 'local-timeout: MSH did not return to its prompt')
    local_drop = check_disconnect('local-disconnect', peer_reports[3], disconnected_level)
    if b'ble: radio disconnected\r\n' not in local('local-disconnect'):
        dx32_errors.append('local-disconnect: missing confirmed disconnect diagnostic')
    require(local('local-disconnect').endswith(base.PROMPT), 'local-disconnect: MSH did not return to its prompt')
    records = [json.loads(line[5:]) for line in ble('telemetry-connected-no-auth').splitlines() if line.startswith(b'@AIR ')]
    require(records and all(rec['v'] == 2 and rec['co2_ppm'] == 522 for rec in records),
            'expected independent telemetry is missing or malformed')
    stacks = {}
    for name in ('tshell', 'bleauth', 'airtx', 'envsamp'):
        row = re.search(rb'^' + name.encode() + rb' +\d+ +\S+ +0x[\da-fA-F]+ +0x[\da-fA-F]+ +(\d+)%',
                        local('stack-watermarks'), re.M)
        if row is None or int(row[1]) >= 90:
            raise ValueError(f'{name} stack watermark missing or >= 90%')
        stacks[name] = int(row[1])
    coalesced = len(echo_payloads) < len(ECHO_BURST)
    pb4_reservation, pb4_errors = check_pb4(monitor, local('pb4-reservation'), ble('pb4-reservation'),
                                          args.pb4_active_low)
    failures = [*dx32_errors, *pb4_errors]
    if args.require_async_aggregation and not coalesced:
        failures.append(f'FinSH echo did not coalesce: {len(ECHO_BURST)} echo bytes in {len(echo_payloads)} '
                        f'authenticated frames; payload lengths {echo_payload_lengths}')
    result = dict(verdict='FAIL' if failures else 'PASS', failures=failures,
                  elf_sha256=sha, pb4_active_low=args.pb4_active_low, authenticated_msh=True,
                  byte_stream='authenticated S2C',
                  persisted_after_reset=True, reconnect_challenge_distinct=True, telemetry=records,
                  stack_high_water_percent=stacks, cancelled_provisioning_does_not_echo=True,
                  abandoned_handshake_expires_and_recovers=True, explicit_disconnect_flush_and_reconnect=not dx32_errors,
                  dx32_disconnect_drop=drop, dx32_disconnect_timeout=hold,
                  dx32_disconnect_local_timeout=local_hold, dx32_disconnect_local_drop=local_drop,
                  pb4_reservation=pb4_reservation,
                  timeout_telemetry=timeout_records,
                  finsh_echo_bytes=len(ECHO_BURST), finsh_echo_frame_payload_lengths=echo_payload_lengths,
                  finsh_echo_coalesced=coalesced)
    (out / 'summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
    require(not failures, '; '.join(failures))


if __name__ == '__main__':
    sys.exit(main())
