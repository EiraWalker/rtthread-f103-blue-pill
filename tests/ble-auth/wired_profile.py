#!/usr/bin/env python3
"""Test the wired Profile command on the production ELF with a simulated UART3 peer."""
import argparse
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import subprocess

runner = spec_from_file_location('ble_auth_runner', Path(__file__).with_name('run.py'))
assert runner is not None and runner.loader is not None
auth = module_from_spec(runner)
runner.loader.exec_module(auth)

QUERY = b'AT+ADVDATA\r\n'
HIDDEN = b'ble: enter 64 hex digits, then Enter (hidden); Ctrl+C cancels'
INITIAL_HIDDEN = b'ble: enter 64 hex digits for initial PSK, then Enter (hidden); Ctrl+C cancels'
CONFIRM = b'ble: replace existing key? (y/n)'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('elf', 'renode', 'out'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--expect-sha256', required=True)
    parser.add_argument('--check-key-timeout', action='store_true', help='also wait for the real hidden-input timeout')
    args = parser.parse_args()
    elf, out = args.elf.resolve(), args.out.resolve()
    if hashlib.sha256(elf.read_bytes()).hexdigest() != args.expect_sha256:
        parser.error('ELF SHA-256 does not match --expect-sha256')
    padding = auth.air.flash_padding(elf, flash_kib=128)
    out.mkdir(parents=True)
    script = auth.auth_machine(elf, out)
    script += ['emulation SetAdvanceImmediately true', 'emulation SetGlobalSerialExecution true',
               'emulation SetQuantum "0.002"', 'sysbus.cpu PerformanceInMips 8']
    up, down = auth.link_levels(False)
    delay, inp = auth.delay, auth.inp
    command = inp(1, b'ble profile\r')
    script += [down, delay('0.300')]
    auth.capture_phase(script, out, 'sync', *inp(1, b'version\x15'), delay('0.080'))

    def phase(name, *steps):
        auth.capture_phase(script, out, name, *steps, *command, delay('0.500'))

    help_cases = (
        ('help-explicit', b'ble help\r', True),
        ('help-bare', b'ble\r', True),
        ('help-unknown', b'ble bogus\r', False),
        ('help-incomplete', b'ble key\r', False),
        ('help-invalid-action', b'ble msh bogus\r', False),
        ('help-extra-arg', b'ble profile extra\r', False),
        ('help-partial-name', b'ble prof\r', False),
    )
    for name, cmd, _ in help_cases:
        auth.capture_phase(script, out, name, *inp(1, cmd), delay('0.150'))

    maximum = '1234' + 'AB' * 16
    phase('valid', 'sysbus.dx32Peer ArmManufacturer "584422345000000F" false 0 true')
    phase('max', f'sysbus.dx32Peer ArmManufacturer "{maximum}" false 0 true')
    phase('empty', 'sysbus.dx32Peer ArmManufacturer "" false 0 true')
    phase('invalid', 'sysbus.dx32Peer ArmManufacturer "12ZZ00" false 0 true')
    phase('too-long', f'sysbus.dx32Peer ArmManufacturer "{maximum}01" false 0 true')
    phase('truncated-line', 'sysbus.dx32Peer ArmManufacturer "123456" false 0 false')
    phase('silent', 'sysbus.dx32Peer Reset')
    phase('connected', up, delay('0.030'))
    phase('edge-during-tx', down, delay('0.030'), 'sysbus.dx32Peer ArmManufacturer "1234" false 3 true')
    phase('edge-during-reply', down, delay('0.030'), 'sysbus.dx32Peer ArmManufacturer "123499" true 0 true')
    phase('recovery', down, delay('0.030'), 'sysbus.dx32Peer ArmManufacturer "0000" false 0 true')
    session = auth.exchange(2, 1, bytes(range(0x20, 0x30)))
    auth.capture_phase(script, out, 'initial-key', *inp(1, b'ble key set\r'), delay('0.050'),
                       *inp(1, auth.KEY.hex().encode() + b'\r'), delay('0.200'))
    auth.capture_phase(script, out, 'keep-key', *inp(1, b'ble key set\r'), delay('0.050'),
                       *inp(1, b'n\r\n'), delay('0.070'))
    script += [*inp(1, b'ble msh enable\r'), delay('0.200'), up, delay('0.050')]
    auth.capture_phase(script, out, 'unauthenticated', *inp(3, b'ble key erase\rble msh disable\r'), delay('0.120'))
    auth.capture_phase(script, out, 'remote', *inp(3, session[0]), delay('0.120'),
                       *inp(3, session[2]), delay('0.200'))
    steps = []
    for seq, cmd in enumerate((b'ble profile\r', b'ble key set\r', b'ble key status\r',
                               b'ble msh enable\r', b'ble auth status\r'), 1):
        steps += [*inp(3, auth.frame(0x10, seq, cmd, session[4])), delay('0.250')]
    auth.capture_phase(script, out, 'permissions', *steps)
    auth.capture_phase(script, out, 'takeover', *inp(1, b'\x15'), delay('0.100'))
    phase('takeover-busy')

    late_input = b'abcd0123'
    script += [down, delay('0.050')]
    cancel_cases = [('replace-cancel-split', [delay('0.060'), *inp(1, b'\x03'), delay('0.100')])]
    if args.check_key_timeout:
        cancel_cases.append(('replace-timeout-split', [delay('60.100')]))
    for name, finish in cancel_cases:
        auth.capture_phase(script, out, name,
                           *inp(1, b'ble key set\r'), delay('0.060'), *inp(1, b'y\r'), *finish,
                           *inp(1, b'\n' + late_input + b'\r'), delay('0.100'),
                           *inp(1, b'version\r'), delay('0.150'))

    replacement = bytes(reversed(auth.KEY))
    auth.capture_phase(script, out, 'replace-key',
                       *inp(1, b'ble key set\r\n'), delay('0.060'), *inp(1, b'y\r\n'), delay('0.060'),
                       *inp(1, replacement.hex().encode() + b'\r'), delay('0.200'))

    def replacement_session(boot, serial):
        return auth.peer_exchange(replacement, auth.UID, bytes((serial,)) * 16,
                                  boot.to_bytes(8, 'big') + serial.to_bytes(8, 'big'))

    off = replacement_session(3, 2)
    erase = replacement_session(5, 3)
    for name, peer, cmd, status in (
        ('disable', off, b'ble msh disable\r', b'ble auth status\r'),
        ('erase', erase, b'ble key erase\r', b'ble key status\r'),
    ):
        auth.capture_phase(script, out, name + '-auth', up, delay('0.050'),
                           *inp(3, peer[0]), delay('0.120'), *inp(3, peer[2]), delay('0.200'))
        auth.capture_phase(script, out, name, *inp(3, auth.frame(0x10, 1, cmd, peer[4])), delay('0.200'))
        auth.capture_phase(script, out, name + '-revoked',
                           *inp(3, auth.frame(0x10, 2, b'version\r', peer[4])), delay('0.150'),
                           *inp(1, status), delay('0.180'))
        auth.capture_phase(script, out, name + '-no-reauth', down, delay('0.040'), up, delay('0.050'),
                           *inp(3, peer[0]), delay('0.180'))
        script += [down, delay('0.050')]
        if name == 'disable':
            script += [*inp(1, b'ble msh enable\r'), delay('0.200')]

    program = out / 'run.resc'
    program.write_text('\n'.join(script) + '\n', encoding='utf-8')
    with (out / 'monitor.log').open('wb') as log:
        subprocess.run([str(args.renode.resolve()), '--disable-gui', '--console', '--plain', '--hide-analyzers',
                        '--config', str(out / 'renode.config'), '-e', f'include {auth.base.monitor_path(program)}; quit'],
                       cwd=out, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                       timeout=300 if args.check_key_timeout else 150, check=True)
    monitor = auth.acceptance.check_monitor(auth.sc8, out, padding, ble_uart=True)
    auth.require('No such command or device:' not in monitor, 'Renode command failed')
    sync = (out / 'sync.uart').read_bytes()
    auth.require(sync.endswith(b'\r\n@PROFILE1 READY\r\n\r\n' + auth.base.PROMPT),
                 f'local Ctrl+U did not clear input and emit readiness: {sync!r}')
    expected_help = [
        b'BLE shell commands:',
        b'ble help           - Show BLE command help',
        b'ble profile        - Read manufacturer data (local only)',
        b'ble key set        - Set or replace PSK (local only)',
        b'ble key erase      - Erase PSK',
        b'ble key status     - Show PSK status',
        b'ble msh enable     - Enable BLE MSH',
        b'ble msh disable    - Disable BLE MSH',
        b'ble auth status    - Show BLE authentication status',
        b'ble disconnect     - Disconnect BLE session',
    ]
    for name, _, success in help_cases:
        local = (out / (name + '.uart')).read_bytes()
        rows = local.splitlines()
        auth.require(rows.count(expected_help[0]) == 1, f'{name}: help heading missing or duplicated: {local!r}')
        start = rows.index(expected_help[0])
        auth.require(rows[start:start + len(expected_help)] == expected_help and local.endswith(auth.base.PROMPT),
                     f'{name}: wrong help output: {local!r}')
        auth.require((b'ble: command failed' not in local) == success,
                     f'{name}: wrong command result: {local!r}')
        auth.require(b'@PROFILE1 MFG' not in local and b'enter 64 hex digits' not in local and
                     not (out / (name + '.ble.uart')).read_bytes(),
                     f'{name}: help must not execute a management command')
    initial = (out / 'initial-key.uart').read_bytes()
    auth.require(INITIAL_HIDDEN in initial.splitlines() and HIDDEN not in initial and CONFIRM not in initial
                 and b'ble: configuration saved' in initial
                 and auth.KEY.hex().encode() not in initial and initial.endswith(auth.base.PROMPT),
                 'initial key set did not save without echo or confirmation')
    kept = (out / 'keep-key.uart').read_bytes()
    auth.require(CONFIRM in kept and HIDDEN not in kept and b'ble: key replacement canceled' in kept
                 and b'configuration saved' not in kept and kept.endswith(auth.base.PROMPT),
                 'declining key replacement did not preserve the key and prompt')
    for name, _ in cancel_cases:
        canceled = (out / (name + '.uart')).read_bytes()
        auth.require(HIDDEN in canceled and b'ble: hidden input canceled' in canceled
                     and late_input not in canceled and b'configuration saved' not in canceled
                     and b'RT-Thread' in canceled and canceled.endswith(auth.base.PROMPT),
                     f'{name}: split confirmation CRLF must not end hidden-input quarantine')
    rotated = (out / 'replace-key.uart').read_bytes()
    auth.require(0 <= rotated.find(CONFIRM) < rotated.find(HIDDEN) and INITIAL_HIDDEN not in rotated
                 and b'ble: configuration saved' in rotated and rotated.endswith(auth.base.PROMPT)
                 and replacement.hex().encode() not in rotated and not (out / 'replace-key.ble.uart').read_bytes(),
                 'confirmed replacement did not save without echo')
    for name, expected, sent in (
        ('valid', '584422345000000F', QUERY), ('max', maximum, QUERY), ('empty', 'none', QUERY),
        ('invalid', 'error', QUERY), ('too-long', 'error', QUERY), ('truncated-line', 'error', QUERY),
        ('silent', 'error', QUERY),
        ('connected', 'busy', b''), ('edge-during-tx', 'busy', QUERY[:3]),
        ('edge-during-reply', 'busy', QUERY), ('recovery', '0000', QUERY),
        ('takeover-busy', 'busy', b''),
    ):
        local = (out / (name + '.uart')).read_bytes()
        radio = (out / (name + '.ble.uart')).read_bytes()
        rows = [line for line in local.splitlines() if line.startswith(b'@PROFILE1')]
        auth.require(rows == [f'@PROFILE1 MFG {expected}'.encode()] and local.endswith(auth.base.PROMPT),
                     f'{name}: wrong wired response; got {local!r}')
        auth.require(radio == sent, f'{name}: wrong UART3 bytes; got {radio!r}')
    radio = (out / 'remote.ble.uart').read_bytes()
    handshake = session[1] + session[3]
    auth.require(radio.startswith(handshake), 'remote test did not authenticate')
    remote = b''.join(auth.load_frames(radio[len(handshake):] + (out / 'permissions.ble.uart').read_bytes(), session[5]))
    for message in (b'ble: profile unavailable while BLE is connected',
                    b'ble: key set requires USB/UART for secure provisioning', b'ble: key configured',
                    b'ble: configuration saved', b'ble: MSH enabled; auth authenticated'):
        auth.require(message in remote.splitlines(), f'missing authenticated result: {message!r}')
    auth.require(not any(token in remote for token in (b'@PROFILE1', HIDDEN, INITIAL_HIDDEN, CONFIRM)),
                 'a restricted command reached local-only I/O')
    auth.require(not (out / 'unauthenticated.ble.uart').read_bytes()
                 and not (out / 'unauthenticated.uart').read_bytes(), 'unverified UART3 bytes reached the shell')
    for name, peer, state, command_echo in (
        ('disable', off, b'ble: MSH disabled; auth unauthenticated', b'ble msh disable\r\n'),
        ('erase', erase, b'ble: key not configured', b'ble key erase\r\n'),
    ):
        initial_radio = (out / (name + '-auth.ble.uart')).read_bytes()
        handshake = peer[1] + peer[3]
        auth.require(initial_radio.startswith(handshake), f'{name}: authentication with the replacement key failed')
        initial_frames = initial_radio[len(handshake):]
        frames = auth.load_frames(initial_frames + (out / (name + '.ble.uart')).read_bytes(), peer[5])
        cmd_output = b''.join(frames[len(auth.load_frames(initial_frames, peer[5])):])
        auth.require(command_echo.startswith(cmd_output), f'{name}: revocation must send at most the command echo')
        local = (out / (name + '-revoked.uart')).read_bytes()
        auth.require(state in local.splitlines() and local.endswith(auth.base.PROMPT)
                     and not (out / (name + '-revoked.ble.uart')).read_bytes()
                     and not (out / (name + '-no-reauth.ble.uart')).read_bytes(),
                     f'{name}: state change, revocation, or return to local console failed')
    takeover = (out / 'takeover.uart').read_bytes()
    auth.require(takeover.endswith(b'\r\n@PROFILE1 READY\r\n\r\n' + auth.base.PROMPT) and
                 not (out / 'takeover.ble.uart').read_bytes(),
                 f'one local Ctrl+U must acknowledge takeover without BLE output: {takeover!r}')
    print('PASS: wired Profile, local key set/decline/replace, authenticated permissions, disable/erase revocation, and takeover.')
    print('PASS: quarantined delayed hidden input after ' + ('Ctrl+C and timeout.' if args.check_key_timeout else 'Ctrl+C.'))


if __name__ == '__main__':
    main()
