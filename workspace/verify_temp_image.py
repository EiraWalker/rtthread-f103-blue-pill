import argparse
import re
import struct
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('elf', type=Path)
parser.add_argument('binary', type=Path)
parser.add_argument('--nm', required=True)
parser.add_argument('--baseline', type=Path)
args = parser.parse_args()

def symbols(elf):
    output = subprocess.check_output([args.nm, '--defined-only', str(elf)], text=True)
    return {m.group(2): int(m.group(1), 16)
            for m in re.finditer(r'^([0-9a-f]+) [A-Za-z] (\S+)$', output, re.M)}

names = symbols(args.elf)
commands = {name[7:] for name in names if name.startswith('__fsym_')
            and not name.endswith(('_name', '_desc'))}
expected = {'reboot', 'list', 'version', 'clear', 'free', 'ps', 'help', 'temp'}
assert commands == expected, f'MSH command set: missing={expected - commands}, extra={commands - expected}'
assert all(name in names for name in ('temp', 'msh_exec', 'finsh_system_init', 'Reset_Handler', 'bluepill_st_cdc_console_output'))
image = args.binary.read_bytes()
assert 0 < len(image) <= 64 * 1024, len(image)
sp, reset = struct.unpack_from('<II', image)
assert 0x20000000 < sp <= 0x20005000 and sp % 8 == 0, hex(sp)
assert reset == (names['Reset_Handler'] | 1), hex(reset)
if args.baseline:
    before = symbols(args.baseline)
    assert names['__bss_end'] == before['__bss_end'], 'static SRAM grew'
    for name in ('tshell', 'finsh_thread_stack', 'st_cdc_rx_queue', 'st_cdc_tx_queue'):
        assert (name in names) == (name in before), name
print(f'PASS: {len(image)}-byte image; MSH commands: {", ".join(sorted(commands))}; reset and SRAM check passed')
