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

from protocol_vectors import frame, mac

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'tests/renode-air'))
import acceptance
import run as air

sc8, base = air.sc8, air.base
KEY = bytes(range(1, 33))  # public, synthetic only
UID = bytes(range(0x10, 0x1c))
ECHO_BURST = b'version 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrst'


def handshake_packet(kind, data):
    return bytes((0xb7, 1, kind)) + len(data).to_bytes(2, 'big') + data


def exchange(boot, serial, nc):
    ns = boot.to_bytes(8, 'big') + serial.to_bytes(8, 'big')
    transcript = b'BPM1\x01' + UID + nc + ns
    prk = mac(nc + ns, KEY)
    c2s, s2c = (mac(prk, transcript + name + b'\x01') for name in (b'c2s', b's2c'))
    return (handshake_packet(1, nc), handshake_packet(2, UID + ns + mac(KEY, b'server' + transcript)),
            handshake_packet(3, mac(KEY, b'client' + transcript)),
            handshake_packet(4, mac(s2c, b'finished' + transcript)), c2s, s2c)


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


def build_script(elf, out):
    platform = out / 'auth.repl'
    repl = (ROOT / 'tests/renode/blue-pill.repl').read_text()
    repl = repl.replace('size: 0x10000', 'size: 0x20000', 1)
    repl = repl.replace('flashInterface: Memory.ArrayMemory @ sysbus 0x40022000\n    size: 0x24',
                        'flashInterface: Miscellaneous.BluePillAuthFlash @ sysbus <0x40022000, +0x24>')
    repl += '\ngpioPortB:\n    BleLink -> exti@4\n\nuid: Memory.ArrayMemory @ sysbus 0x1ffff7e8\n    size: 0xc\n'
    for rel in ('tests/renode-sc8/blue-pill-sc8.repl', 'tests/renode-ble/blue-pill-ble.repl'):
        repl += '\n' + '\n'.join((ROOT / rel).read_text().splitlines()[1:])
    platform.write_text(repl, encoding='ascii')
    script = ['include ' + base.monitor_path(HERE / 'BluePillAuthFlash.cs')]
    script += sc8.machine(elf, 'release', platform=platform, flash_kib=128)
    script += ['sysbus.flashInterface BlankJournal']
    for i in range(0, 12, 4):
        script += [f'sysbus WriteDoubleWord {0x1ffff7e8 + i:#x} {int.from_bytes(UID[i:i+4], "little"):#x}']
    script += air.fixture_commands('ready')

    def delay(s):
        return f'emulation RunFor "{s}"'

    def inp(port, data):
        return [cmd for byte in data for cmd in (f'sysbus.usart{port} WriteChar {byte:#04x}', delay('0.002'))]

    def phase(name, *steps):
        paths = [out / f'{name}.uart', out / f'{name}.ble.uart']
        script.extend(f'sysbus.usart{port} CreateFileBackend {base.monitor_path(path)} true' for port, path in zip((1, 3), paths))
        script.extend(steps)
        script.extend(f'sysbus.usart{port} CloseFileBackend {base.monitor_path(path)}' for port, path in zip((1, 3), paths))

    a = exchange(2, 1, bytes(range(0x20, 0x30)))
    b = exchange(2, 2, bytes(range(0x30, 0x40)))
    c = exchange(3, 1, bytes(range(0x40, 0x50)))
    abandoned = exchange(3, 2, bytes(range(0x50, 0x60)))
    retry = exchange(3, 3, bytes(range(0x60, 0x70)))
    after_close = exchange(3, 4, bytes(range(0x70, 0x80)))
    up, down = 'sysbus.gpioPortB SetBleLink true', 'sysbus.gpioPortB SetBleLink false'
    phase('boot', delay('0.300'))
    phase('legacy-rejected', *inp(1, b'ble msh on\r'), delay('0.100'), up, delay('0.025'),
          *inp(3, b'\x1dhelp\r' + a[0]), delay('0.100'))
    phase('provision', *inp(1, b'ble key set\r'), delay('0.025'), *inp(1, KEY.hex().encode() + b'\r'),
          delay('0.200'), *inp(1, b'ble msh enable\r'), delay('0.200'))
    phase('challenge', *inp(3, a[0]), delay('0.100'))
    phase('proof', *inp(3, a[2]), delay('0.200'))
    phase('shell', *inp(3, frame(0x10, 1, b'version\r', a[4])), delay('0.250'))
    phase('remote-key-rejected', *inp(3, frame(0x10, 2, b'ble key status\r', a[4])), delay('0.200'))
    phase('duplicate-rejected', *inp(3, frame(0x10, 2, b'ble key status\r', a[4])), delay('0.200'))
    phase('reconnect-challenge', down, delay('0.025'), up, delay('1.125'), *inp(3, b'\x1d' + b[0]), delay('0.120'))
    phase('old-proof-rejected', *inp(3, a[2]), delay('1.200'))
    phase('reboot', down, delay('0.025'), 'machine Reset', 'sysbus.cpu VectorTableOffset 0x08000000',
          'sysbus WriteDoubleWord 0x40010800 0x44444444', delay('0.35'), *inp(1, b'ble key status\r'), delay('0.180'))
    phase('restart-challenge', up, delay('0.030'), *inp(3, c[0]), delay('0.120'))
    phase('restart-proof', *inp(3, c[2]), delay('0.170'))
    phase('disconnect', down, delay('0.030'), *inp(3, b'\x1dhelp\r'), delay('0.050'), *inp(1, b'help\r'), delay('0.170'))
    phase('telemetry-disconnected', *inp(1, b'air ble enable\r'), delay('5.500'))
    phase('telemetry-connected-no-auth', up, delay('5.500'))
    phase('stack-watermarks', *inp(1, b'ps\r'), delay('0.250'))
    phase('cancel-local-provisioning', down, delay('0.035'), *inp(1, b'ble key set\r'), delay('0.040'),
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
    phase('explicit-disconnect', *inp(3, frame(0x10, 3, b'ble disconnect\r', retry[4])), delay('0.220'))
    phase('closed-session', *inp(3, frame(0x10, 4, b'help\r', retry[4])), delay('0.100'),
          *inp(1, b'help\r'), delay('0.170'))
    phase('after-explicit-reconnect', down, delay('0.035'), up, delay('0.035'),
          *inp(3, after_close[0]), delay('0.110'), *inp(3, after_close[2]), delay('0.200'),
          *inp(3, frame(0x10, 1, b'version\r', after_close[4])), delay('0.200'))
    return script, (a, b, c, abandoned, retry, after_close)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('elf', 'renode', 'out'):
        parser.add_argument('--' + arg, type=Path, required=True)
    parser.add_argument('--expect-sha256', required=True)
    parser.add_argument('--require-async-aggregation', action='store_true',
                        help='fail if the FinSH echo burst is sent as one authenticated frame per byte')
    args = parser.parse_args()
    elf, out = args.elf.resolve(), args.out.resolve()
    sha = hashlib.sha256(elf.read_bytes()).hexdigest()
    if sha != args.expect_sha256:
        parser.error('ELF SHA-256 does not match --expect-sha256')
    padding = air.flash_padding(elf, flash_kib=128)
    out.mkdir(parents=True)
    script, (a, b, c, abandoned, retry, after_close) = build_script(elf, out)
    program = out / 'run.resc'
    program.write_text('\n'.join(script) + '\n', encoding='utf-8')
    with (out / 'monitor.log').open('wb') as log:
        subprocess.run([str(args.renode.resolve()), '--disable-gui', '--console', '--plain', '--hide-analyzers',
                        '--config', str(out / 'renode.config'), '-e', f'include {base.monitor_path(program)}; quit'],
                       cwd=out, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=215, check=True)
    acceptance.check_monitor(sc8, out, padding, ble_uart=True)
    local = lambda phase: (out / (phase + '.uart')).read_bytes()
    ble = lambda phase: (out / (phase + '.ble.uart')).read_bytes()
    require(base.PROMPT in local('boot'), 'local prompt missing at boot')
    require(b'ble: rejected' in local('legacy-rejected') and not ble('legacy-rejected'),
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
    require(b'key and MSH settings require local USB/UART' in decoded, 'remote key administration was not rejected')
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
    closed = b''.join(load_frames(ble('explicit-disconnect'), retry[5], seq))
    require(closed == b'ble disconnect\r\nble: session closed\r\n',
            'explicit disconnect did not deliver its complete authenticated reply before revocation')
    require(not ble('closed-session') and b'RT-Thread shell commands:' in local('closed-session'),
            'explicit disconnect did not block further BLE MSH and restore local ownership')
    reconnected = ble('after-explicit-reconnect')
    expected = after_close[1] + after_close[3]
    require(reconnected.startswith(expected), 'fresh handshake failed after explicit disconnect and link cycle')
    reopened = b''.join(load_frames(reconnected[len(expected):], after_close[5]))
    require(base.PROMPT in reopened and b'version\r\n' in reopened and reopened.endswith(base.PROMPT),
            'fresh session did not resume the native shell after explicit disconnect')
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
    result = dict(verdict='FAIL' if args.require_async_aggregation and not coalesced else 'PASS',
                  elf_sha256=sha, authenticated_msh=True, byte_stream='authenticated S2C',
                  persisted_after_reset=True, reconnect_challenge_distinct=True, telemetry=records,
                  stack_high_water_percent=stacks, cancelled_provisioning_does_not_echo=True,
                  abandoned_handshake_expires_and_recovers=True, explicit_disconnect_flush_and_reconnect=True,
                  finsh_echo_bytes=len(ECHO_BURST), finsh_echo_frame_payload_lengths=echo_payload_lengths,
                  finsh_echo_coalesced=coalesced)
    (out / 'summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
    require(result['verdict'] == 'PASS', f'FinSH echo did not coalesce: {len(ECHO_BURST)} echo bytes in '
            f'{len(echo_payloads)} authenticated frames; payload lengths {echo_payload_lengths}')


if __name__ == '__main__':
    main()
