"""Read-only ELF/BIN verification for baseline and ST fallback; no device access."""
import argparse
import hashlib
from pathlib import Path
import re
import struct
import subprocess
import tempfile

p = argparse.ArgumentParser()
p.add_argument('elf', type=Path)
p.add_argument('binary', type=Path)
p.add_argument('--base-only', action='store_true')
a = p.parse_args()
tools = Path(__file__).resolve().parents[1] / 'toolchain/bin'

def arm(cmd, *args):
    return subprocess.check_output([str(tools / f'arm-none-eabi-{cmd}.exe'), *map(str, args)])

symbols = {}
for line in arm('nm', '-S', '--defined-only', a.elf).decode().splitlines():
    m = re.fullmatch(r'([0-9a-f]+) (?:([0-9a-f]+) )?(\w) (\S+)', line)
    if m:
        symbols[m[4]] = (int(m[1], 16), int(m[2] or '0', 16), m[3])

raw = a.binary.read_bytes()
with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as work:
    extracted = Path(work) / 'load.bin'
    arm('objcopy', '-O', 'binary', a.elf, extracted)
    assert raw == extracted.read_bytes(), 'BIN does not match ELF load bytes'

section_report = arm('objdump', '-h', a.elf).decode()
sections = {}
for m in re.finditer(r'^\s*\d+ (\.[\w.]+)\s+(\w+)\s+(\w+)\s+(\w+)\s+\w+\s+2\*\*\d+\s*\n\s*([^\n]+)', section_report, re.M):
    sections[m[1]] = (*map(lambda x: int(x, 16), (m[2], m[3], m[4])), m[5])
rom, ram = (0x08000000, 0x08010000), (0x20000000, 0x20005000)
for name, (size, vma, lma, flags) in sections.items():
    if 'ALLOC' in flags:
        low, high = ram if vma >= ram[0] else rom
        assert low <= vma <= vma + size <= high, (name, vma, size)
    if 'LOAD' in flags:
        assert rom[0] <= lma <= lma + size <= rom[1], (name, lma, size)
assert len(raw) <= rom[1] - rom[0] and sections['.text'][1] == rom[0]

def vector(index):
    return struct.unpack_from('<I', raw, 4 * index)[0]

def check_vector(index, name):
    assert vector(index) == symbols[name][0] | 1, (index, name, hex(vector(index)))

assert vector(0) == symbols['_estack'][0] and ram[0] < vector(0) <= ram[1] and vector(0) % 4 == 0
check_vector(1, 'Reset_Handler')
check_vector(16 + 37, 'USART1_IRQHandler')
for name in ('finsh_system_init', 'msh_exec', 'rt_hw_console_output', 'rt_hw_console_getchar'):
    assert symbols[name][2] == 'T', (name, symbols[name])
for name in ('.init', '.fini'):
    dis = arm('objdump', '-d', '-j', name, a.elf).decode()
    assert re.search(r'\bbx\s+lr\b', dis), (name, dis)
print(f'PASS baseline boot vectors, CRT, Nano console/MSH, ELF/BIN equality, ROM/SRAM limits ({len(raw)} BIN bytes)')
if a.base_only:
    raise SystemExit(0)

for name in ('HAL_PCD_Init', 'HAL_PCD_IRQHandler', 'HAL_PCDEx_PMAConfig',
             'HAL_PCD_ResetCallback', 'HAL_PCD_SetupStageCallback',
             'USBD_LL_Init', 'USBD_CDC_ReceivePacket', 'USBD_CDC_TransmitPacket',
             'USBD_CDC', 'bluepill_st_cdc_console_poll', 'bluepill_st_cdc_console_output',
             'bluepill_st_cdc_start', 'st_cdc_alloc', 'st_cdc_setup_allowed'):
    assert name in symbols, f'ST CDC symbol missing: {name}'
assert vector(0) % 8 == 0, 'candidate initial MSP is not 8-byte aligned'
assert not any(n.startswith(('tud_', 'tusb_', 'dcd_')) for n in symbols), 'TinyUSB accidentally linked'
for index, name in ((19, 'USB_HP_CAN1_TX_IRQHandler'), (20, 'USB_LP_CAN1_RX0_IRQHandler'), (42, 'USBWakeUp_IRQHandler')):
    check_vector(16 + index, name)
    assert symbols[name][2] == 'T' and symbols[name][0] != symbols['Default_Handler'][0]

# The board-owned descriptor arrays are writable; translate through the ELF .data LMA.
def obj_bytes(name):
    vaddr, size, _ = symbols[name]
    for length, vma, lma, flags in sections.values():
        if 'LOAD' in flags and vma <= vaddr < vaddr + size <= vma + length:
            offset = lma + vaddr - vma - rom[0]
            return raw[offset:offset + size]
    raise AssertionError(f'not in load image: {name}')

dev = obj_bytes('st_cdc_device_desc')
assert len(dev) == 18 and dev[:8] == bytes.fromhex('1201000202020040'), 'device must advertise 02/02 for inbox Windows Usbser'
assert dev[8:12] == bytes.fromhex('09120400') and dev[17] == 1
cfg = obj_bytes('st_cdc_config_desc')
assert len(cfg) == 67 and cfg[:7] == bytes.fromhex('09024300020100')
assert cfg[7:9] == bytes((0x80, 50))
items = []
i = 0
while i < len(cfg):
    n = cfg[i]
    assert n >= 2 and i + n <= len(cfg)
    items.append(cfg[i:i+n])
    i += n
assert [x[2:8] for x in items if x[1] == 4] == [b'\x00\x00\x01\x02\x02\x01', b'\x01\x00\x02\x0a\x00\x00']
assert sorted((x[2], x[3], int.from_bytes(x[4:6], 'little')) for x in items if x[1] == 5) == [(1, 2, 64), (0x81, 2, 64), (0x82, 3, 8)]
# Actual linked table consumed by USBD_LL_Init: address, offset, buffer size.
pma = obj_bytes('st_cdc_pma')
assert len(pma) == 30
mappings = list(struct.iter_unpack('<HHH', pma))
assert mappings == [(0, 64, 64), (128, 128, 64), (129, 192, 64), (130, 256, 8), (1, 264, 64)]
end = 64  # eight 8-byte BTABLE slots
for ep, offset, size in mappings:
    assert offset % 2 == 0 and end <= offset < offset + size <= 512
    end = offset + size
for name, min_size in (('st_cdc_rx_packet', 64), ('st_cdc_tx_packet', 64), ('st_cdc_ep0_tail', 64), ('st_cdc_class_storage', 512), ('st_cdc_rx_queue', 512), ('st_cdc_tx_queue', 2048)):
    pos, size, kind = symbols[name]
    assert size >= min_size and ram[0] <= pos < pos + size <= ram[1] and kind.lower() == 'b', (name, pos, size, kind)

def check_call(caller, callee):
    addr = symbols[callee][0]
    dis = arm('objdump', '-d', f'--disassemble={caller}', a.elf).decode()
    assert re.search(rf'\s(?:bl|blx|b\.w)\s+{addr:x}\s+<', dis), f'{caller} has no linked call to {callee}'

for caller, callee in (
        ('rt_hw_console_output', 'bluepill_st_cdc_console_output'),
        ('rt_hw_console_getchar', 'bluepill_st_cdc_console_poll'),
        ('finsh_thread_entry', 'rt_hw_console_take_rx_reset'),
        ('USB_LP_CAN1_RX0_IRQHandler', 'HAL_PCD_IRQHandler'),
        ('USB_HP_CAN1_TX_IRQHandler', 'HAL_PCD_IRQHandler'),
        ('HAL_PCD_SetupStageCallback', 'USBD_LL_SetupStage'),
        ('_cdc_worker', 'HAL_RCCEx_GetPeriphCLKFreq'),
        ('USBD_LL_Init', 'HAL_PCDEx_PMAConfig')):
    check_call(caller, callee)
assert '__rt_init_bluepill_st_cdc_start' in symbols
print('PASS ST CDC/HAL_PCD link, USB HP/LP/wake vectors, FS descriptors, PMA map and dedicated SRAM buffers')
print('SHA-256', hashlib.sha256(raw).hexdigest(), a.binary.resolve())
