#!/usr/bin/env python3
"""Test the unmodified air release ELF against both sensor peers in Renode."""

import argparse
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SC8_RUNNER = HERE.parent / 'renode-sc8' / 'run.py'
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('sc8_harness', SC8_RUNNER)
sc8 = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sc8
spec.loader.exec_module(sc8)
base = sc8.base
RELEASE = base.ROOT / 'archive/air' / 'rtthread-blue-pill-air.elf'


def flash_padding(elf, *, flash_kib=64):
    """Validate file-backed loads; identify Renode's phantom Flash zero-fill spill."""
    data = elf.read_bytes()
    sc8.fail(len(data) >= 52 and data[:7] == b'\x7fELF\x01\x01\x01', 'Expected a little-endian ELF32 image')
    e_type, machine = struct.unpack_from('<HH', data, 16)
    phoff, = struct.unpack_from('<I', data, 28)
    phentsize, phnum = struct.unpack_from('<HH', data, 42)
    sc8.fail((e_type, machine, phentsize) == (2, 40, 32) and phnum and phoff >= 52
             and phoff + phentsize * phnum <= len(data), 'Invalid ARM executable program headers')
    sc8.fail(flash_kib in (64, 128), f'Unsupported Flash budget: {flash_kib} KiB')
    flash_start = 0x08000000
    flash_end = flash_start + flash_kib * 1024
    ram_start, ram_end = 0x20000000, 0x20005000
    padding = []
    ram_tail = None
    backed_flash = False
    file_ranges = []
    for slot in range(phnum):
        kind, offset, virtual, physical, file_size, mem_size, _flags, _align = struct.unpack_from(
            '<8I', data, phoff + phentsize * slot)
        if kind != 1:
            continue
        sc8.fail(file_size <= mem_size, f'PT_LOAD {slot} file bytes exceed memsz')
        if not mem_size:
            continue
        ram = ram_start <= virtual and virtual + mem_size <= ram_end
        rom = flash_start <= virtual and virtual + mem_size <= flash_end
        sc8.fail(ram or rom, f'PT_LOAD {slot} has an out-of-range runtime VMA')
        if file_size:
            sc8.fail(offset + file_size <= len(data)
                     and flash_start <= physical <= flash_end - file_size,
                     f'PT_LOAD {slot} has invalid file bytes or exceeds the {flash_kib} KiB Flash window')
            end = physical + file_size
            sc8.fail(all(end <= low or physical >= high for low, high in file_ranges),
                     f'PT_LOAD {slot} overlaps file-backed Flash from another segment')
            file_ranges.append((physical, end))
            backed_flash |= rom and virtual == physical == flash_start
        else:
            # GNU ld anchors BSS after the file image or after its NOLOAD
            # stack, with an optional 8-byte alignment for .bss. No other LMA
            # is allowed, and the runtime VMA must stay contiguous in SRAM.
            sc8.fail(ram and ram_tail is not None and virtual == ram_tail[0]
                     and physical in ram_tail[1],
                     f'PT_LOAD {slot} is not a contiguous SRAM zero-fill tail')
        if ram:
            load_end = physical + mem_size
            ram_tail = (virtual + mem_size, {physical + file_size, load_end, (load_end + 7) & ~7})
        if physical + mem_size > flash_end:
            sc8.fail(ram, 'Only a RAM segment can have an ELF zero-fill tail outside modeled Flash')
            end = physical + mem_size - 1
            # The load warning spans the whole zero-fill tail, including
            # the final word of a mixed .data/.stack segment.
            start = max(flash_end, physical)
            if start <= end:
                padding.append(f'<0x{start:08X}, 0x{end:08X}>')
    sc8.fail(backed_flash, 'Missing file-backed Flash PT_LOAD at 0x08000000')
    return padding


def run(elf, out, renode, interactive, fixture, expected_sha, live_uart=False, background=False):
    from acceptance import release_script, verify

    sc8.fail(elf.is_file(), f'ELF missing: {elf}')
    elf_hash = base.digest(elf)
    sc8.fail(expected_sha is None or elf_hash == expected_sha, f'Unexpected ELF hash: {elf_hash}')
    padding = flash_padding(elf)
    version = subprocess.check_output([str(renode), '--version'], text=True, timeout=15).strip()
    sc8.fail(version.splitlines() and version.splitlines()[0] == base.VERSION,
             f'Expected {base.VERSION}, got {version!r}')
    if out is None:
        (HERE / 'out').mkdir(exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix='uart-' if interactive else 'release-', dir=HERE / 'out'))
    else:
        out.mkdir(parents=True, exist_ok=False)
    print(f'Evidence: {out}', flush=True)
    resc = out / 'run.resc'
    args = [str(renode), '--console', '--plain', '--config', str(out / 'renode.config')]
    include = f'include {base.monitor_path(resc)}'
    if interactive:
        lines = (sc8.machine(elf, 'release', log_level=3) + fixture_commands(fixture)
                 + [base.capture_uart(out / 'interactive.uart')])
        if live_uart:
            lines.append('showAnalyzer sysbus.usart1')
        else:
            args += ['--disable-gui', '--hide-analyzers']
        lines.append('start')
        resc.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        print('In the Renode Monitor, enter: uart_connect sysbus.usart1\n'
              'Then type MSH commands directly (e.g. air sensor). '
              'Press Escape twice to return to the Monitor; quit exits Renode.', flush=True)
        subprocess.run([*args, '-e', include], cwd=out, check=True)
        return

    inputs = (Path(__file__), HERE / 'acceptance.py', SC8_RUNNER, sc8.OLD / 'run_tests.py',
              sc8.OLD / 'blue-pill.repl', sc8.REPL, *sc8.MODELS)
    input_hashes = {p: base.digest(p) for p in inputs}
    resc.write_text('\n'.join(release_script(sc8, elf, out, fixture_commands, background)) + '\n', encoding='utf-8')
    args += ['--disable-gui', '--hide-analyzers', '-e', include + '; quit']
    summary = {'gate': 'air-release', 'background_sampling': background,
               'renode': version, 'monitor_command': args, 'elf_zero_fill_spill': padding,
               'elf': str(elf), 'elf_sha256': elf_hash,
               'input_sha256': {p.relative_to(base.ROOT).as_posix(): sha for p, sha in input_hashes.items()}}
    try:
        with (out / 'monitor.log').open('wb') as monitor:
            subprocess.run(args, cwd=out, stdin=subprocess.DEVNULL, stdout=monitor, stderr=subprocess.STDOUT,
                           timeout=300, check=True)
        sc8.fail(base.digest(elf) == elf_hash and all(base.digest(path) == sha for path, sha in input_hashes.items()),
                 'ELF or simulator inputs changed while running')
        results = verify(sc8, out, padding, background)
        summary.update(verdict='PASS', tests_passed=len(results), cases=results)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        summary.update(verdict='FAIL', reason=str(exc))
        raise
    finally:
        summary['evidence_sha256'] = {p.name: base.digest(p) for p in
                                      (resc, out / 'monitor.log', *sorted(out.glob('*.uart'))) if p.is_file()}
        (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(f'air-release: {len(results)}/{len(results)} PASS ({elf_hash})')


FIXTURES = {'ready': ('ready', 0), 'bad-crc': ('bad-crc', 0), 'cold': ('cold', 0),
            'co2-silent': ('ready', 3), 'co2-outside': ('ready', 1),
            'co2-bad-crc': ('ready', 2), 'co2-resync': ('ready', 4), 'co2-truncated': ('ready', 7)}


def fixture_commands(name):
    scenario, mode = FIXTURES[name]
    return [f'sysbus.gpioPortB SetScenario "{scenario}"', f'sysbus WriteDoubleWord 0x60000020 {mode}']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--elf', type=Path, default=RELEASE)
    parser.add_argument('--out', type=Path, help='new evidence directory (default: unique run under tests/renode-air/out)')
    parser.add_argument('--renode', type=Path, default=base.TOOL)
    parser.add_argument('--expect-sha256', help='reject an unexpected ELF before launch')
    parser.add_argument('--interactive', action='store_true', help='open the Renode Monitor for uart_connect sysbus.usart1')
    parser.add_argument('--live-uart', action='store_true', help='also open a separate USART1 analyzer for debugging')
    parser.add_argument('--background-sampling', action='store_true', help='expect periodic snapshots rather than historical watch-triggered reads')
    parser.add_argument('--fixture', choices=FIXTURES, help='interactive fixture (default: ready)')
    args = parser.parse_args()
    if args.fixture and not args.interactive:
        parser.error('--fixture requires --interactive')
    if args.live_uart and not args.interactive:
        parser.error('--live-uart requires --interactive')
    try:
        run(args.elf.resolve(), args.out.resolve() if args.out else None, args.renode.resolve(),
            args.interactive, args.fixture or 'ready', args.expect_sha256, args.live_uart, args.background_sampling)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
