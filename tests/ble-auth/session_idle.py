"""BPM1 inactivity acceptance through the simulated Blue Pill UARTs."""
import hashlib
import json
import re
import subprocess
from typing import Any


DEFAULT_IDLE_MS = 300_000
SAMPLE_INTERVAL_SEC = 5


def read_tick_address(h, nm, elf):
    symbols = subprocess.check_output([str(nm.resolve()), '-S', '--defined-only', str(elf)], text=True, timeout=15)
    ticks = re.findall(r'^([0-9a-fA-F]+) 0{7}4 [bB] rt_tick$', symbols, re.M)
    h.require(len(ticks) == 1, 'expected exactly one 32-bit BSS symbol named rt_tick')
    address = int(ticks[0], 16)
    h.require(address % 4 == 0 and 0x20000000 <= address <= 0x20004ffc, 'rt_tick is outside Blue Pill SRAM')
    return address


def script_for(h, elf, out, idle_ms, active_low, tick_addr=None):
    script = h.auth_machine(elf, out)
    # Reduce wall-clock work in the CPU model; keep the RT-Thread tick and
    # modeled USART clocks intact and still pace each injected wire byte.
    script += ['emulation SetAdvanceImmediately true', 'emulation SetGlobalSerialExecution true',
               'emulation SetQuantum "0.002"',
               'sysbus.cpu PerformanceInMips 8']
    up, down = h.link_levels(active_low)
    inp, delay = h.inp, h.delay
    watch_seconds = (idle_ms or 12_000) / 1000 + 0.25
    quiet_seconds = (idle_ms or DEFAULT_IDLE_MS) / 1000 + 0.25
    sessions = {}

    def phase(name, *steps):
        h.capture_phase(script, out, name, *steps)

    def authenticate(name):
        serial = len(sessions) + 1
        nc = bytes(range(0x20 + 16 * (serial - 1), 0x20 + 16 * serial))
        session = sessions[name] = h.exchange(2, serial, nc)
        # A stale authenticated command can be rejected again after the
        # session's initial cooldown. Allow the normal failure throttle.
        phase(name + '-auth', down, delay('0.050'), up, delay('1.150' if serial > 1 else '0.050'),
              *inp(3, session[0]), delay('0.110'), *inp(3, session[2]), delay('0.210'))
        return session[4]

    def send(sequence, payload, key):
        return inp(3, h.frame(0x10, sequence, payload, key))

    phase('idle-boot', down, delay('0.300'))
    phase('idle-provision', *inp(1, b'ble key set\r'), delay('0.025'),
          *inp(1, h.KEY.hex().encode() + b'\r'), delay('0.200'),
          *inp(1, b'ble msh enable\r'), delay('5.500'))
    key = authenticate('watch')
    phase('watch-start', *send(1, b'air watch\r', key), delay('0.250'))
    # No central bytes while this crosses the RX-only expiry time. Capture
    # a subsequent sample in a phase which begins strictly after the deadline.
    phase('watch-before-boundary', delay(f'{watch_seconds:.3f}'))
    phase('watch-past-boundary', delay('5.500'))
    phase('watch-ctrl-c', *send(2, b'\x03', key), delay('0.250'))
    phase('watch-version', *send(3, b'version\r', key), delay('0.250'))

    if idle_ms:
        key = authenticate('rx-only')
        # Empty BPM1 DATA is invalid. FinSH ignores a NUL payload, so one
        # valid C2S record refreshes RX without generating an S2C frame.
        phase('rx-only-keepalive', delay(f'{idle_ms * 0.75 / 1000:.3f}'),
              *send(1, b'\0', key), delay(f'{idle_ms * 0.50 / 1000:.3f}'))
        phase('rx-only-version', *send(2, b'version\r', key), delay('0.250'))

    # Enable plaintext telemetry before claiming the shell. No UART1 input
    # (which would itself preempt BLE) occurs until after the idle probe.
    phase('idle-enable-telemetry', down, delay('0.050'), *inp(1, b'air ble enable\r'), delay('0.200'))
    key = authenticate('quiet')
    if tick_addr is None:
        phase('quiet-before-boundary', delay(f'{quiet_seconds:.3f}'))
    else:
        # Only the disabled case uses this optional clock seam: prove
        # survival across the old default without a five-minute Renode wait.
        # The Blue Pill BSP runs at 1000 Hz; don't change auth or timer state.
        phase('quiet-before-boundary', delay('6.250'))
        script += [
            f'python "bus = self.Machine[\'sysbus\']; addr = {tick_addr:#x}; '
            f'old = bus.ReadDoubleWord(addr); bus.WriteDoubleWord(addr, (old + {DEFAULT_IDLE_MS}) & 0xffffffff); '
            "print('IDLE_CLOCK_ADVANCE %d %d' % (old, bus.ReadDoubleWord(addr)))\"",
        ]
    phase('quiet-past-boundary', delay('5.500'))
    phase('quiet-version', *send(1, b'version\r', key), delay('0.250'))
    if idle_ms:
        phase('quiet-local-help', *inp(1, b'help\r'), delay('0.250'))
    key = authenticate('fresh')
    phase('fresh-version', *send(1, b'version\r', key), delay('0.250'))
    return script, sessions


def split_wire(h, raw, label):
    """Demux only at record boundaries, never search inside a BPM1 frame."""
    packets, records = [], []
    while raw:
        if raw.startswith(b'@AIR '):
            line, end, raw = raw.partition(b'\n')
            h.require(end, f'{label}: fragmented @AIR record')
            record = json.loads(line[5:])
            h.require(isinstance(record, dict) and record.get('v') == 2 and record.get('co2_ppm') == 522,
                      f'{label}: unexpected telemetry: {record!r}')
            records.append(record)
        else:
            h.require(raw.startswith(b'\xb7\x01') and len(raw) >= 5,
                      f'{label}: unauthenticated or truncated UART3 output: {raw[:32]!r}')
            size = 5 + int.from_bytes(raw[3:5], 'big')
            h.require(5 < size <= 93 and len(raw) >= size, f'{label}: incomplete BPM1 packet')
            packets.append(raw[:size])
            raw = raw[size:]
    return b''.join(packets), records


def dashboard_times(h, raw, label):
    title = h.acceptance.styled(h.acceptance.TITLE, 254, bold=True).encode('ascii')
    parts = raw.split(b'\r\n' + title)
    h.require(not parts[0], f'{label}: unexpected bytes before the first dashboard')
    elapsed = []
    for part in parts[1:]:
        sample = b'\r\n' + title + part
        match = re.search(rb'elapsed (\d\d):(\d\d):(\d\d)', sample)
        h.require(match is not None, f'{label}: dashboard has no elapsed time')
        h.acceptance.verify_dashboard(h.require, sample.decode('ascii').replace('\r\n', '\n'),
                                      label, elapsed=match[0].decode('ascii'))
        hours, minutes, seconds = map(int, match.groups())
        elapsed.append(hours * 3600 + minutes * 60 + seconds)
    return elapsed


def verify(h, out, sessions, idle_ms, result):
    def local(label):
        return (out / f'{label}.uart').read_bytes()

    def remote(label):
        return split_wire(h, (out / f'{label}.ble.uart').read_bytes(), label)

    def shell(label, session, seq):
        wire, telemetry = remote(label)
        frames = h.load_frames(wire, session[5], seq)
        return b''.join(frames), seq + len(frames), telemetry

    def prompt_seq(name):
        session = sessions[name]
        wire, _ = remote(name + '-auth')
        expected = session[1] + session[3]
        h.require(wire.startswith(expected), f'{name}: CHALLENGE/DONE did not match the independent peer')
        frames = h.load_frames(wire[len(expected):], session[5])
        h.require(b''.join(frames) == b'\r\n' + h.base.PROMPT, f'{name}: authenticated native prompt missing')
        return len(frames) + 1

    def version(label, session, seq):
        text, _, _ = shell(label, session, seq)
        h.require(text.startswith(b'version\r\n') and b'RT-Thread' in text and text.endswith(h.base.PROMPT),
                  f'{label}: authenticated version reply/prompt missing')

    h.require(h.base.PROMPT in local('idle-boot'), 'idle test did not boot to the local prompt')
    provision = local('idle-provision')
    h.require(provision.count(b'configuration saved') == 2 and h.KEY.hex().encode() not in provision
              and remote('idle-provision') == (b'', []), 'idle test could not provision without leakage')

    def watch():
        session = sessions['watch']
        seq = prompt_seq('watch')
        first, seq, _ = shell('watch-start', session, seq)
        h.require(first.startswith(b'air watch\r\n'), 'watch command was not echoed by the authenticated shell')
        pre, seq, _ = shell('watch-before-boundary', session, seq)
        post, seq, _ = shell('watch-past-boundary', session, seq)
        pre_samples = dashboard_times(h, first[len(b'air watch\r\n'):] + pre, 'watch-before-boundary')
        post_samples = dashboard_times(h, post, 'watch-past-boundary')
        result['watch_elapsed_seconds_through_boundary'] = pre_samples
        result['watch_elapsed_seconds_past_boundary'] = post_samples
        h.require(len(pre_samples) >= 2, 'watch: fewer than two authenticated dashboards before the checkpoint')
        h.require(post_samples, 'watch: no authenticated dashboard after the RX-only timeout with zero central bytes')
        samples = pre_samples + post_samples
        h.require(all(b - a == SAMPLE_INTERVAL_SEC for a, b in zip(samples, samples[1:])),
                  'watch: dashboard timestamps skipped or repeated samples')
        stopped, seq, _ = shell('watch-ctrl-c', session, seq)
        stop_reply = b'air: watch stopped\r\n' + h.base.PROMPT
        # Ctrl+C resets the editor too; FinSH may redraw its returned prompt.
        h.require(stopped in (stop_reply, stop_reply + b'\r\n' + h.base.PROMPT),
                  'watch: authenticated Ctrl+C did not stop the command and return to the native prompt')
        version('watch-version', session, seq)
        result['watch_ctrl_c_and_next_command'] = True

    def rx_only():
        session = sessions['rx-only']
        seq = prompt_seq('rx-only')
        h.require(remote('rx-only-keepalive') == (b'', []) and not local('rx-only-keepalive'),
                  'rx-only: NUL keepalive unexpectedly caused output')
        version('rx-only-version', session, seq)
        result['rx_only_keepalive_without_output'] = True

    def quiet():
        session = sessions['quiet']
        h.require(b'air: BLE telemetry enabled' in local('idle-enable-telemetry'),
                  'quiet: could not enable the independent telemetry sender')
        seq = prompt_seq('quiet')
        for label in ('quiet-before-boundary', 'quiet-past-boundary'):
            wire, records = remote(label)
            h.require(not wire and records, f'{label}: expected only complete @AIR telemetry records')
            result[label.replace('-', '_') + '_telemetry_count'] = len(records)
        if idle_ms:
            wire, _ = remote('quiet-version')
            h.require(not wire, 'quiet: plaintext @AIR telemetry kept an otherwise idle session alive')
            help_text = local('quiet-local-help')
            h.require(b'RT-Thread shell commands:' in help_text and help_text.endswith(h.base.PROMPT),
                      'quiet: local Shell did not work after idle expiry')
            result['idle_shell_revoked_despite_plaintext_telemetry'] = True
        else:
            version('quiet-version', session, seq)
            result['disabled_accepts_shell_after_default_interval'] = True

    def fresh():
        version('fresh-version', sessions['fresh'], prompt_seq('fresh'))
        result['fresh_auth_and_shell_after_link_cycle'] = True

    for check in (watch, *((rx_only,) if idle_ms else ()), quiet, fresh):
        try:
            check()
        except ValueError as exc:
            result['failures'].append(str(exc))


def run(h, elf, out, args, sha, padding):
    out.mkdir(parents=True, exist_ok=False)
    result: dict[str, Any] = dict(gate='bpm1-session-idle', verdict='FAIL', failures=[], elf=str(elf), elf_sha256=sha,
                                 session_idle_ms=args.session_idle_ms, pb4_active_low=args.pb4_active_low)
    renode = str(args.renode.resolve())
    try:
        result['renode'] = subprocess.check_output([renode, '--version'], text=True, timeout=15).strip()
        program = out / 'run.resc'
        tick_addr = read_tick_address(h, args.session_idle_nm, elf) if args.session_idle_nm else None
        script, sessions = script_for(h, elf, out, args.session_idle_ms, args.pb4_active_low, tick_addr)
        program.write_text('\n'.join(script) + '\n', encoding='utf-8')
        result['virtual_duration_seconds'] = round(sum(float(line.split('"')[1]) for line in script
                                                       if line.startswith('emulation RunFor ')), 3)
        with (out / 'monitor.log').open('wb') as log:
            subprocess.run([renode, '--disable-gui', '--console', '--plain', '--hide-analyzers',
                            '--config', str(out / 'renode.config'), '-e', f'include {h.base.monitor_path(program)}; quit'],
                           cwd=out, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           timeout=max(360, int(result['virtual_duration_seconds']) * 3), check=True)
        h.require(hashlib.sha256(elf.read_bytes()).hexdigest() == sha, 'ELF changed while Renode was running')
        monitor = h.acceptance.check_monitor(h.sc8, out, padding, ble_uart=True)
        h.require('No such command or device:' not in monitor, 'Renode monitor could not find a command/device')
        if tick_addr is not None:
            advances = re.findall(r'^IDLE_CLOCK_ADVANCE (\d+) (\d+)$', monitor, re.M)
            h.require(len(advances) == 1, 'missing or repeated Renode rt_tick advance')
            before, after = map(int, advances[0])
            h.require((after - before) & 0xffffffff == DEFAULT_IDLE_MS, 'Renode rt_tick advance did not take effect')
            result['renode_rt_tick_advance'] = dict(address=f'{tick_addr:#x}', before=before, after=after)
        for capture in out.glob('*.uart'):
            if not capture.name.endswith('.ble.uart'):
                h.require(b'assertion failed at function:' not in capture.read_bytes(),
                          f'RT-Thread assertion in {capture.name}')
        verify(h, out, sessions, args.session_idle_ms, result)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result['failures'].append(str(exc))
    result['verdict'] = 'FAIL' if result['failures'] else 'PASS'
    (out / 'summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
    return not result['failures']
