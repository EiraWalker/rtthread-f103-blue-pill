#!/usr/bin/env python3
"""Test the air watch-to-FinSH handoff boundary (no USB CDC model).

Exit 0: final image recovered; 1: initial image reproduced the stuck watch;
2: bad inputs, simulator failure, or an unexpected observation.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SC8_RUNNER = HERE.parent / 'renode-sc8' / 'run.py'
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('sc8_harness', SC8_RUNNER)
sc8 = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sc8
spec.loader.exec_module(sc8)
base = sc8.base
AIR = base.ROOT / 'air'
IMAGES = {
    'initial': (AIR / 'initial-candidate/rtthread-blue-pill-air.elf',
                '96131cacb12f493560e586ea039904ace368e6853f4240bbd49f69ba3c80d998'),
    'final': (AIR / 'rtthread-blue-pill-air.elf',
              '65a45fddb93469bf94944c77a0819d1e580706cd4020ba8ea34b6dc8de881633'),
}
PHASES = ('boot', 'watch-first', 'handoff', 'idle', 'help-after-idle')
READBACKS = ('before_write', 'immediately_after_write', 'after_resume', 'after_help')
SAMPLE = (b'Temperature: 22.64 C, Comfortable\r\n'
          b'Humidity: 24.51 %RH, Very dry\r\n'
          b'CO2: 522 ppm, Excellent\r\n')


def handoff_address(nm_output):
    symbols = [line.strip().split() for line in nm_output.splitlines()]
    matches = [parts for parts in symbols if parts and parts[-1] == 'handoff']
    sc8.fail(len(matches) == 1 and len(matches[0]) == 4,
             f'Expected exactly one sized handoff symbol: {matches!r}')
    address, size, kind, _ = matches[0]
    address, size = int(address, 16), int(size, 16)
    sc8.fail(size == 1 and kind == 'b' and 0x20000000 <= address < 0x20005000,
             f'handoff is not one local BSS byte in guest SRAM: {matches[0]!r}')
    return f'0x{address:08x}'


def loader_padding(program_headers):
    # Renode uses p_paddr and p_memsz, zero-filling past p_filesz. The RAM
    # segments have Flash LMAs, so their NOBITS tails can cross the Flash end.
    flash_start, flash_limit = 0x08000000, 0x08010000
    loads = [line.split() for line in program_headers.splitlines() if line.strip().startswith('LOAD ')]
    sc8.fail(bool(loads), 'No ELF program LOAD headers')
    allowed = []
    for load in loads:
        _, _, address, file_bytes, memory_bytes = (int(value, 16) for value in load[1:6])
        sc8.fail(flash_start <= address < flash_limit and address + file_bytes <= flash_limit
                 and file_bytes <= memory_bytes, f'ELF has file-backed bytes outside modeled Flash: {load!r}')
        if address + memory_bytes > flash_limit:
            allowed.append(f'Tried to access bytes at non-existing peripheral in range '
                           f'<0x{flash_limit:08X}, 0x{address + memory_bytes - 1:08X}>.')
    return allowed


def script(elf, out, address):
    read = f'sysbus ReadByte {address}'
    steps = (
        ['emulation RunFor "1.250"'],
        [*base.rx_line('air --watch'), 'emulation RunFor "0.250"'],
        [read, f'sysbus WriteByte {address} 0x01', read, 'emulation RunFor "0.250"', read],
        ['emulation RunFor "5.250"'],
        [*base.rx_line('air --help'), 'emulation RunFor "0.250"', read],
    )
    lines = sc8.machine(elf, 'release') + [
        'sysbus.gpioPortB SetScenario "ready"', 'sysbus WriteDoubleWord 0x60000020 0',
    ]
    for phase, commands in zip(PHASES, steps, strict=True):
        lines += sc8.capture(out, phase, commands)
    return '\n'.join(lines) + '\n'


def verify(out, image, allowed_warnings):
    green = image == 'final'
    monitor = (out / 'monitor.log').read_text(encoding='utf-8', errors='replace')
    warnings = re.findall(r'^.*\[WARNING\] sysbus: (Tried to access bytes at non-existing peripheral in range .*\.)$',
                          monitor, re.M)
    sc8.fail(warnings == allowed_warnings, f'Unexpected ELF load range warnings: {warnings!r}')
    for warning in allowed_warnings:
        monitor = monitor.replace(warning, '', 1)
    sc8.fail(not sc8.FAULTS.search(monitor) and '0x00534338' in monitor,
             'Renode monitor/platform/UART error or missing peer; see monitor.log')
    sensor_rows = sc8.SC8_REPORT.findall(monitor)
    aht_rows = sc8.AHT_REPORT.findall(monitor)
    sc8.fail(all(tuple(row[0] for row in rows) == PHASES for rows in (sensor_rows, aht_rows)),
             'Missing, unordered, or extra sensor reports')
    sensor = {row[0]: row[1:] for row in sensor_rows}
    aht = {row[0]: row[1:] for row in aht_rows}
    sc8.verify_boot(out, sensor, aht)
    uart = {name: (out / (name + '.uart')).read_bytes() for name in PHASES[1:]}
    expected_header = b'elapsed 00:00:00' if green else b'uptime 00:00:01'
    sc8.fail(uart['watch-first'] == b'air --watch\r\n===========' + expected_header + b'===========\r\n' + SAMPLE,
             f'First report must complete exactly once before injection: {uart["watch-first"]!r}')
    readbacks = [int(m, 16) for m in re.findall(r'^\s*0x(0{0,7}[01])[ \t]*$', monitor, re.M)]
    expected = [0, 1, 0, 0] if green else [0, 1, 1, 1]
    sc8.fail(readbacks == expected, f'Wrong handoff readbacks: expected {expected}, got {readbacks}')
    # In UART fallback, ordinary command completion prints one prompt; the
    # FinSH RX-reset handler then emits a fresh prompt once it consumes the flag.
    if green:
        sc8.fail(uart['handoff'] == base.PROMPT + b'\r\n' + base.PROMPT,
                 f'Expected completion and RX-reset prompts: {uart["handoff"]!r}')
        sc8.fail(not uart['idle'], f'Watch emitted output after handoff: {uart["idle"]!r}')
        help_text = uart['help-after-idle']
        sc8.fail(help_text.startswith(b'air --help\r\nUsage: air [--sensor | --classify | --watch | --help]\r\n')
                 and b'(elapsed); Ctrl+C to stop\r\n' in help_text
                 and help_text.endswith(b'  air --help      Show this help\r\n' + base.PROMPT)
                 and help_text.count(base.PROMPT) == 1,
                 f'Shell did not run air --help and return to the prompt: {help_text!r}')
    else:
        sc8.fail(not uart['handoff'] and not uart['help-after-idle']
                 and uart['idle'] == b'===========uptime 00:00:06===========\r\n' + SAMPLE,
                 f'Initial image did not reproduce continued sampling with no prompt or help reply: {uart!r}')
    for phase in PHASES[1:]:
        sampled = phase == 'watch-first' or (phase == 'idle' and not green)
        sc8.verify_bus(phase, sensor[phase], sc8.REQUEST if sampled else '',
                       sc8.SAMPLE if sampled else '', (0,) if sampled else ())
        bus = ';'.join((base.STATUS, base.TRIGGER, base.BUSY, base.WARM)) if sampled else ''
        sc8.fail(aht[phase] == ('44444444', '0000', bus), f'Unexpected AHT20 bus in {phase}: {aht[phase]!r}')
    return dict(handoff_readbacks=dict(zip(READBACKS, readbacks, strict=True)),
                idle_virtual_seconds='5.250', idle_sensor_requests=int(not green),
                help_responded=green, handoff_prompts=uart['handoff'].count(base.PROMPT))


def run(image, out):
    elf, expected_sha = IMAGES[image]
    sc8.fail(base.digest(elf) == expected_sha, f'Unexpected ELF identity: {elf}')
    inputs = (Path(__file__), SC8_RUNNER, sc8.OLD / 'run_tests.py',
              sc8.OLD / 'blue-pill.repl', sc8.REPL, *sc8.MODELS)
    input_hashes = {path: base.digest(path) for path in inputs}
    nm = base.ROOT / 'workspace/toolchain/bin/arm-none-eabi-nm.exe'
    nm_cmd = [str(nm), '--defined-only', '-S', str(elf)]
    nm_raw = subprocess.check_output(nm_cmd, timeout=15)
    address = handoff_address(nm_raw.decode('ascii'))
    readelf_cmd = [str(nm.with_name('arm-none-eabi-readelf.exe')), '-lW', str(elf)]
    headers = subprocess.check_output(readelf_cmd, timeout=15)
    allowed_warnings = loader_padding(headers.decode('ascii'))
    version = subprocess.check_output([str(base.TOOL), '--version'], text=True, timeout=15).strip()
    sc8.fail(version.splitlines() and version.splitlines()[0] == base.VERSION, f'Wrong Renode: {version!r}')
    sc8.fail(out.is_relative_to(AIR) and out != AIR, 'Evidence must be in a new air/ subdirectory')
    out.mkdir(parents=True, exist_ok=False)
    (out / 'symbols.txt').write_bytes(nm_raw)
    (out / 'program-headers.txt').write_bytes(headers)
    resc = out / 'run.resc'
    resc.write_text(script(elf, out, address), encoding='utf-8')
    args = [str(base.TOOL), '--disable-gui', '--console', '--plain', '--hide-analyzers',
            '--config', str(out / 'renode.config'), '-e', f'include {base.monitor_path(resc)}; quit']
    summary = dict(image=image, elf=elf.relative_to(base.ROOT).as_posix(), elf_sha256=expected_sha,
                   renode=version, handoff_address=address, nm_command=nm_cmd, readelf_command=readelf_cmd,
                   monitor_command=args, allowed_load_padding_warnings=allowed_warnings,
                   runner_command=[sys.executable, *sys.argv], scope='Injected guest RAM flag; USART1 only, no USB CDC model',
                   input_sha256={p.relative_to(base.ROOT).as_posix(): sha for p, sha in input_hashes.items()})
    try:
        with (out / 'monitor.log').open('wb') as monitor:
            summary['renode_exit'] = subprocess.run(args, cwd=out, stdin=subprocess.DEVNULL, stdout=monitor,
                                                    stderr=subprocess.STDOUT, timeout=120).returncode
        sc8.fail(summary['renode_exit'] == 0, f'Renode exited {summary["renode_exit"]}; see monitor.log')
        sc8.fail(base.digest(elf) == expected_sha and all(base.digest(p) == sha for p, sha in input_hashes.items()),
                 'ELF or simulator inputs changed while running')
        summary.update(verify(out, image, allowed_warnings))
        summary['verdict'] = 'GREEN' if image == 'final' else 'RED (expected regression)'
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        summary.update(verdict='ERROR', reason=str(exc))
        raise
    finally:
        evidence = (resc, out / 'symbols.txt', out / 'program-headers.txt', out / 'monitor.log', *sorted(out.glob('*.uart')))
        summary['evidence_sha256'] = {p.name: base.digest(p) for p in evidence if p.is_file()}
        (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(f'{image}: {summary["verdict"]}; {out}')
    return 0 if image == 'final' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', choices=IMAGES)
    parser.add_argument('--out', required=True, type=Path, help='new evidence directory inside air/')
    args = parser.parse_args()
    try:
        return run(args.image, args.out.resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
