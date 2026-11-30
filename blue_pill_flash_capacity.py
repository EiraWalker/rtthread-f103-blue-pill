#!/usr/bin/env python3
"""Read or verify 128 KiB Flash on an STM32F103 Blue Pill via ST-LINK.

The default operation reads the size register only. --write-test erases and
writes the previously blank upper 64 KiB, restores it, and resets the board.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
DEFAULT_CUBE = Path('E:/STM32/bin/STM32_Programmer_CLI.exe')
DEFAULT_OPENOCD = Path('D:/Zephyr/zephyr-sdk-1.0.1/hosttools/openocd/bin/openocd.exe')
BASE = 0x08000000
HALF = 64 * 1024
PAGE = 1024
UPPER = BASE + HALF
TOP_PAGE = UPPER + HALF - PAGE
BLANK = b'\xff' * HALF
UID_WORDS = (0x1FFFF7E8, 0x1FFFF7EC, 0x1FFFF7F0)


class CapacityError(RuntimeError):
    pass


def need(condition, message):
    if not condition:
        raise CapacityError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run_capacity_test(board, work, expected_lower):
    before = board.snapshot('before-a')
    need(board.snapshot('before-b') == before, 'Pre-test reads differ; nothing written')
    lower, upper = before
    need(lower == expected_lower, 'Lower Flash does not exactly match the reference firmware and blank tail')
    need(upper == BLANK, 'Upper Flash is not blank; no write test is safe with this script')
    need(lower[-PAGE:] == BLANK[:PAGE], 'Lower mirror of the final page is not blank')
    backup = work / 'before.bin'
    with backup.open('xb') as output:
        output.write(lower + upper)
        output.flush()
        os.fsync(output.fileno())
    need(backup.read_bytes() == lower + upper, 'Pre-test backup did not read back exactly')

    pattern_a = struct.pack('<32768H', *((i * 2) ^ 0xA55A for i in range(HALF // 2)))
    pattern_b = bytes(b ^ 0xFF for b in pattern_a)
    probe = pattern_a[-PAGE:]
    phases = (
        ('last-page', probe, TOP_PAGE, 'Erasing internal memory sector 127', upper[:-PAGE] + probe),
        ('pattern-a', pattern_a, UPPER, 'Erasing internal memory sectors [64 127]', pattern_a),
        ('pattern-b', pattern_b, UPPER, 'Erasing internal memory sectors [64 127]', pattern_b),
    )
    for name, data, *_ in phases:
        (work / f'{name}.bin').write_bytes(data)

    try:
        for name, _, address, erase_marker, want in phases:
            board.program(name, work / f'{name}.bin', address, erase_marker)
            read_lower, read_upper = board.snapshot(name, halt=True)
            need(read_lower == lower, f'{name}: lower Flash changed; stopping writes')
            need(read_upper == want, f'{name}: upper Flash did not match its test data')
    finally:
        try:
            saved_lower, saved_upper = board.snapshot('before-restore', halt=True)
            need(saved_lower == lower, 'Lower Flash changed; no automatic erase')
            if saved_upper != upper:
                board.erase_upper()
            need(board.snapshot('restored', halt=True) == before, 'Restored Flash does not match backup')
            board.reset()
        except (CapacityError, OSError, subprocess.SubprocessError) as exc:
            raise CapacityError(f'Restoration/reset could not be confirmed: {exc}. Backup: {backup}') from exc

    return {'verified_flash_bytes': HALF * 2, 'upper_range': '0x08010000–0x0801FFFF',
            'original_and_restored_sha256': sha(lower + upper), 'unchanged_lower_sha256': sha(lower),
            'upper_pattern_sha256': [sha(pattern_a), sha(pattern_b)], 'reset_sent': True}


class Board:
    def __init__(self, args, work):
        self.serial = args.probe_serial.upper()
        self.cube = args.cube.resolve()
        self.openocd = args.openocd.resolve()
        self.scripts = self.openocd.parent.parent / 'share' / 'openocd' / 'scripts'
        self.work = work
        self.uid = None
        self.seq = 0

    def command(self, label, argv):
        self.seq += 1
        path = self.work / f'{self.seq:02d}-{label}.log'
        with path.open('xb') as log:
            result = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, timeout=120)
        text = path.read_bytes().decode('latin-1')
        need(result.returncode == 0 and not re.search(r'(?im)\bError\s*:', text), f'{label} failed; see {path}')
        return text

    def one_probe(self):
        text = self.command('probe-list', [self.cube, '-l', 'st-link'])
        probes = re.findall(r'^\s*ST-LINK SN\s*:\s*([0-9A-Fa-f]+)\b', text, re.M)
        need([sn.upper() for sn in probes] == [self.serial], 'Expected exactly one ST-LINK with the supplied serial')

    def connect(self, mode, *args):
        return [self.cube, '-c', 'port=SWD', f'sn={self.serial}', f'mode={mode}', 'freq=50', *args]

    def identify(self, *, full=False):
        self.one_probe()
        args = ['-r16', '0x1FFFF7E0', '2']
        if full:
            for address in UID_WORDS:
                args += ['-r32', f'0x{address:08X}', '4']
            args += ['-ob', 'displ']
        text = self.command('identify', self.connect('HOTPLUG', *args))
        need(bool(re.search(r'Device ID\s*:\s*0x410\b', text, re.I)), 'Not an STM32F103 medium-density target')
        size = re.search(r'^0x1FFFF7E0\s*:\s*([0-9a-f]{4})\b', text, re.M | re.I)
        need(size is not None, 'Flash size register missing from programmer output')
        kib = int(size[1], 16)
        if full:
            need(kib == 128, f'Flash size register does not report 128 KiB: {kib}')
            need(bool(re.search(r'\bRDP\s*:\s*Disabled\b', text)), 'RDP disabled could not be confirmed')
            uid = []
            for address in UID_WORDS:
                match = re.search(rf'^0x{address:08X}\s*:\s*([0-9a-f]{{8}})\b', text, re.M | re.I)
                need(match is not None, 'Missing STM32 UID in programmer output')
                uid.append(int(match[1], 16))
            need(tuple(uid) not in ((0, 0, 0), (0xFFFFFFFF,) * 3), 'Invalid STM32 UID')
            need(self.uid in (None, tuple(uid)), 'STM32 UID changed; refusing to touch a different target')
            self.uid = tuple(uid)
        return kib

    def open(self, label, instructions):
        self.one_probe()
        # Check the UID in the same OpenOCD session before a halt or reset.
        uid = ' || '.join(f'[lindex $uid {i}] != {word}' for i, word in enumerate(self.uid))
        guard = f'set uid [read_memory 0x1FFFF7E8 32 3]; if {{{uid}}} {{ error "Wrong STM32 UID" }}; '
        return self.command(label, [self.openocd, '-s', self.scripts, '-f', 'interface/stlink.cfg',
                                   '-c', 'transport select hla_swd', '-f', 'target/stm32f1x.cfg',
                                   '-c', 'adapter speed 50; gdb_port disabled; tcl_port disabled; telnet_port disabled',
                                   '-c', 'init; ' + guard + instructions + '; shutdown'])

    def snapshot(self, label, *, halt=False):
        low, high = (self.work / f'{label}-{name}.bin' for name in ('lower', 'upper'))
        paths = [p.as_posix() for p in (low, high)]
        need(not any(c in p for p in paths for c in '{}\r\n'), 'Unsupported character in evidence path')
        cmd = (f'dump_image {{{paths[0]}}} 0x08000000 0x10000; '
               f'dump_image {{{paths[1]}}} 0x08010000 0x10000')
        self.open(f'read-{label}', ('halt; ' if halt else '') + cmd)
        result = low.read_bytes(), high.read_bytes()
        need(all(len(data) == HALF for data in result), f'{label}: short Flash readback')
        return result

    def program(self, label, image, address, erase_marker):
        valid = {TOP_PAGE: PAGE, UPPER: HALF}
        need(valid.get(address) == image.stat().st_size, 'Refusing an out-of-range test write')
        self.identify(full=True)
        text = self.command(f'program-{label}', self.connect('NORMAL', '-halt', '-d', image, hex(address), '-v'))
        erased = re.findall(r'^\s*(Erasing internal memory sectors? .*?)\s*$', text, re.M)
        need(erased == [erase_marker] and 'Download verified successfully' in text,
             f'{label}: expected erase range and successful program/verify were not both reported')

    def erase_upper(self):
        self.identify(full=True)
        text = self.command('erase-upper', self.connect('NORMAL', '-halt', '-e', '[64 127]'))
        need('Existing specified sectors are erased successfully' in text, 'Upper erase not confirmed')

    def reset(self):
        self.open('reset-after-restore', 'reset run')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe-serial', required=True, help='ST-LINK serial from STM32_Programmer_CLI -l st-link')
    parser.add_argument('--write-test', action='store_true', help='Explicitly permit upper pages 64–127 to be erased, written, and restored')
    parser.add_argument('--firmware', type=Path, help='Exact installed raw BIN, required for --write-test')
    parser.add_argument('--cube', type=Path, default=DEFAULT_CUBE)
    parser.add_argument('--openocd', type=Path, default=DEFAULT_OPENOCD)
    parser.add_argument('--evidence-dir', type=Path, default=ROOT / 'capacity-test-runs', help='Local parent for a new evidence folder (contains private Flash snapshots)')
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9A-Fa-f]{24}', args.probe_serial):
        parser.error('--probe-serial must be a 24-digit hexadecimal ST-LINK serial')
    if args.write_test and args.firmware is None:
        parser.error('--write-test requires the exact installed --firmware BIN')
    if not args.cube.is_file() or (args.write_test and not args.openocd.is_file()):
        parser.error('Programmer executable is missing; check --cube and --openocd')
    try:
        if args.write_test:
            image = args.firmware.read_bytes()
            need(8 <= len(image) <= HALF - PAGE, 'Reference firmware must fit below the last lower Flash page')
            stack, reset = struct.unpack_from('<II', image)
            need(0x20000000 < stack <= 0x20005000 and stack % 8 == 0 and BASE <= reset - 1 < UPPER and reset & 1,
                 'Reference file does not look like a Blue Pill raw Flash image at 0x08000000')
            expected_lower = image.ljust(HALF, b'\xff')
        args.evidence_dir.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix='blue-pill-', dir=args.evidence_dir.resolve()))
        print(f'Evidence: {work}', flush=True)
        board = Board(args, work)
        kib = board.identify(full=args.write_test)
        if not args.write_test:
            print(f'Register reports {kib} KiB; no Flash write/readback test was run.')
            return 0
        result = run_capacity_test(board, work, expected_lower)
        (work / 'result.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        print('PASS: 128 KiB address space, both upper patterns verified; Flash restored and reset sent.')
        return 0
    except (CapacityError, OSError, subprocess.SubprocessError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Interrupted; consult evidence and backup before any further write.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
