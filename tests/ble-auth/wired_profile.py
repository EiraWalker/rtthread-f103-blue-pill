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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('elf', 'renode', 'out'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--expect-sha256', required=True)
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
    auth.capture_phase(script, out, 'provision', *inp(1, b'ble key provision\r'), delay('0.050'),
                       *inp(1, auth.KEY.hex().encode() + b'\r'), delay('0.200'))
    auth.capture_phase(script, out, 'already-configured', *inp(1, b'ble key provision\r'), delay('0.050'))
    script += [*inp(1, b'ble msh enable\r'), delay('0.200'), up, delay('0.050')]
    auth.capture_phase(script, out, 'remote', *inp(3, session[0]), delay('0.120'),
                       *inp(3, session[2]), delay('0.200'),
                       *inp(3, auth.frame(0x10, 1, b'ble profile\r', session[4])), delay('0.250'))
    auth.capture_phase(script, out, 'takeover', *inp(1, b'\x15'), delay('0.100'))
    phase('takeover-busy')

    program = out / 'run.resc'
    program.write_text('\n'.join(script) + '\n', encoding='utf-8')
    with (out / 'monitor.log').open('wb') as log:
        subprocess.run([str(args.renode.resolve()), '--disable-gui', '--console', '--plain', '--hide-analyzers',
                        '--config', str(out / 'renode.config'), '-e', f'include {auth.base.monitor_path(program)}; quit'],
                       cwd=out, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=150, check=True)
    monitor = auth.acceptance.check_monitor(auth.sc8, out, padding, ble_uart=True)
    auth.require('No such command or device:' not in monitor, 'Renode command failed')
    sync = (out / 'sync.uart').read_bytes()
    auth.require(sync.endswith(b'\r\n@PROFILE1 READY\r\n\r\n' + auth.base.PROMPT),
                 f'local Ctrl+U did not clear input and emit readiness: {sync!r}')
    expected_help = [
        b'BLE shell commands:',
        b'ble help           - Show BLE command help',
        b'ble profile        - Read manufacturer data (local only)',
        b'ble key provision  - Set initial PSK (local only)',
        b'ble key set        - Set or replace PSK (local only)',
        b'ble key erase      - Erase PSK (local only)',
        b'ble key status     - Show PSK status (local only)',
        b'ble msh enable     - Enable BLE MSH (local only)',
        b'ble msh disable    - Disable BLE MSH (local only)',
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
    provision = (out / 'provision.uart').read_bytes()
    hidden_prompt = b'ble: enter 64 hex digits, then Enter (hidden); Ctrl+C cancels'
    auth.require(hidden_prompt in provision and b'ble: configuration saved' in provision
                 and auth.KEY.hex().encode() not in provision and provision.endswith(auth.base.PROMPT),
                 'local provisioning did not finish without echo')
    existing = (out / 'already-configured.uart').read_bytes()
    auth.require(hidden_prompt not in existing and b'ble: key already configured' in existing,
                 'existing key was not protected from automatic provisioning')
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
    remote = b''.join(auth.load_frames(radio[len(handshake):], session[5]))
    auth.require(b'ble: key and MSH settings require local USB/UART' in remote and b'@PROFILE1' not in remote,
                 'remote session was not denied wired Profile metadata')
    takeover = (out / 'takeover.uart').read_bytes()
    auth.require(takeover.endswith(b'\r\n@PROFILE1 READY\r\n\r\n' + auth.base.PROMPT) and
                 not (out / 'takeover.ble.uart').read_bytes(),
                 f'one local Ctrl+U must acknowledge takeover without BLE output: {takeover!r}')
    print('PASS: wired Profile data, strict CRLF, limits, silence, busy, edge abort, recovery, BLE denial and takeover.')


if __name__ == '__main__':
    main()
