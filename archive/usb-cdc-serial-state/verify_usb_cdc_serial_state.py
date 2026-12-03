"""Validate linked STM32F103 Nano + USB/MSH image without a connected board."""
import argparse
import hashlib
import re
import struct
import subprocess
import tempfile
from pathlib import Path

FLASH, SRAM = 0x08000000, 0x20000000
FLASH_END, SRAM_END = FLASH + 64 * 1024, SRAM + 20 * 1024
USB_IDS = (0x1209, 0x0002)
USB_IRQS = {19: 'USB_HP_CAN1_TX_IRQHandler', 20: 'USB_LP_CAN1_RX0_IRQHandler',
            42: 'USBWakeUp_IRQHandler'}
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--tools', type=Path, required=True)
parser.add_argument('--elf', type=Path, required=True)
parser.add_argument('--bin', type=Path, required=True)
parser.add_argument('--config', type=Path, required=True)
args = parser.parse_args()


def tool(name, *flags):
    return subprocess.check_output([args.tools.resolve() / f'arm-none-eabi-{name}.exe',
                                    *flags], text=True)


image = args.bin.read_bytes()
elf = str(args.elf.resolve())
syms = {}
for line in tool('nm', '-S', '--defined-only', elf).splitlines():
    fields = line.split()
    if len(fields) in (3, 4):
        addr, size = int(fields[0], 16), int(fields[1], 16) if len(fields) == 4 else 0
        syms[fields[-1]] = (addr, size, fields[-2])
sections = {}
lines = tool('objdump', '-h', elf).splitlines()
for i, line in enumerate(lines):
    fields = line.split()
    if len(fields) == 7 and fields[0].isdigit():
        sections[fields[1]] = (*map(lambda n: int(n, 16), fields[2:5]), lines[i + 1])
failures = []


def check(name, fn):
    try:
        print(f'PASS {name}: {fn()}')
    except (KeyError, AssertionError, ValueError) as exc:
        failures.append(name)
        print(f'FAIL {name}: {exc}')


def symbol(name, kinds='TtRr'):
    assert name in syms, f'{name} not linked'
    addr, size, kind = syms[name]
    assert kind in kinds, f'{name} unexpected symbol type {kind}'
    return addr, size


def vector(slot, name, kinds='Tt'):
    actual, = struct.unpack_from('<I', image, 4 * slot)
    addr, _ = symbol(name, kinds)
    assert actual == addr | 1, f'vector {slot}: {actual:#010x} != {addr | 1:#010x}'
    return f'{name}={actual:#010x}'


def disasm(name):
    return tool('objdump', '-d', f'--disassemble={name}', elf)


def calls(fn, *others):
    # objdump may display an address alias (for example _etext == _init).
    targets = {int(match, 16) for match in re.findall(
        r'\bb(?:l|l\.w|\.w|\.n)?\s+([0-9a-f]+) <', disasm(fn))}
    for other in others:
        assert other in syms and syms[other][0] in targets, (fn, other)


def boot():
    config = args.config.read_text()
    for option in ('RT_USING_NANO', 'RT_USING_MSH', 'RT_USING_FINSH', 'RT_USING_CONSOLE',
                   'RT_USING_USER_MAIN', 'RT_USING_COMPONENTS_INIT', 'BSP_NANO_USART1_RX_IRQ'):
        assert re.search(r'^#define ' + option + r'\s*$', config, re.M), option
    assert not re.search(r'^#define (RT_USING_DEVICE|RT_USING_USB_DEVICE|RT_USING_CHERRYUSB)\b', config, re.M)
    stack, = struct.unpack_from('<I', image)
    assert stack == syms['_estack'][0] and SRAM < stack <= SRAM_END, f'invalid reset MSP {stack:#010x}'
    calls('Reset_Handler', 'SystemInit', '__libc_init_array', 'entry')
    calls('entry', 'rt_hw_board_init', 'rt_application_init', 'rt_system_scheduler_start')
    calls('__libc_init_array', '_init')
    for sym in ('_init', '_fini'):
        addr, _ = symbol(sym)
        size = sections[f'.{sym[1:]}'][0]
        assert image[addr - FLASH + size - 2:addr - FLASH + size] == b'\x70\x47', sym
    for sym in ('finsh_system_init', 'msh_exec', 'rt_hw_console_output', 'rt_hw_console_getchar'):
        symbol(sym)
    return ', '.join([f'MSP={stack:#010x}', vector(1, 'Reset_Handler', 'TW'),
                      vector(15, 'SysTick_Handler'), vector(16 + 37, 'USART1_IRQHandler'),
                      'CRT returns; Nano/MSH symbols and startup flags retained'])


def ranges():
    loads, ram = [], []
    for name, (size, vma, lma, flags) in sections.items():
        if size and 'ALLOC' in flags:
            assert FLASH <= vma < vma + size <= FLASH_END or SRAM <= vma < vma + size <= SRAM_END, name
            if vma >= SRAM:
                ram.append(vma + size)
            if 'LOAD' in flags:
                assert FLASH <= lma < lma + size <= FLASH_END, name
                loads.append((lma, lma + size))
    assert min(a for a, _ in loads) == FLASH and max(b for _, b in loads) - FLASH == len(image)
    assert max(ram) == syms['__bss_end'][0]
    with tempfile.TemporaryDirectory(prefix='usb-cdc-verify-') as td:
        out = Path(td) / 'from-elf.bin'
        tool('objcopy', '-O', 'binary', elf, str(out))
        assert out.read_bytes() == image, 'objcopy output differs from the firmware binary'
    return (f'Flash {len(image)}/{FLASH_END - FLASH} B ({FLASH:#010x}..{FLASH + len(image) - 1:#010x}); '
            f'linked SRAM {max(ram)-SRAM}/{SRAM_END-SRAM} B, {SRAM_END-max(ram)} B reserved for runtime heap; '
            f'SHA-256 {hashlib.sha256(image).hexdigest()}')


def at_symbol(name):
    addr, size = symbol(name)
    assert FLASH <= addr < addr + size <= FLASH + len(image), name
    return image[addr-FLASH:addr-FLASH+size]


def descriptors():
    dev = at_symbol('usb_device_descriptor')
    assert len(dev) == 18 and dev[:8] == bytes.fromhex('12010002ef020140'), dev.hex()
    assert struct.unpack_from('<HH', dev, 8) == USB_IDS and dev[17] == 1, dev.hex()
    cfg = at_symbol('usb_configuration_descriptor')
    assert cfg[:2] == b'\x09\x02' and struct.unpack_from('<H', cfg, 2)[0] == len(cfg), cfg.hex()
    assert cfg[4:9] == bytes.fromhex('0201008032'), cfg[:9].hex()
    table = []
    i = 9
    while i < len(cfg):
        size = cfg[i]
        assert size >= 2 and i+size <= len(cfg), 'invalid descriptor length'
        table.append(cfg[i:i+size]); i += size
    assert [d[1] for d in table] == [11, 4, 0x24, 0x24, 0x24, 0x24, 5, 4, 5, 5], table
    assert table[0][2:7] == bytes.fromhex('0002020200'), table[0].hex()
    assert table[1][2:8] == bytes.fromhex('000001020200'), table[1].hex()
    assert table[7][2:8] == bytes.fromhex('0100020a0000'), table[7].hex()
    assert {(d[2], d[3], int.from_bytes(d[4:6], 'little')) for d in table if d[1] == 5} == {
        (0x81, 3, 16), (0x02, 2, 64), (0x82, 2, 64)}
    for s in ('tud_descriptor_device_cb', 'tud_descriptor_configuration_cb',
              'tud_descriptor_string_cb', 'cdcd_control_xfer_cb', 'dcd_init'):
        symbol(s)
    return f'{USB_IDS[0]:04X}:{USB_IDS[1]:04X}, USB 2.0 FS, CDC ACM control/data + 3 endpoints; config {cfg.hex()}'


def usb_vectors():
    for irq, name in USB_IRQS.items():
        calls(name, 'dcd_int_handler')
        print(f'  IRQ {irq}: {vector(16 + irq, name)}')
    calls('dcd_init', 'dcd_connect')
    return 'all three vectors lead to TinyUSB STM32 FSDEV'


def integration():
    for option in ('BSP_NANO_USB_CDC', 'RT_USING_NANO'):
        assert re.search(r'^#define ' + option + r'\s*$', args.config.read_text(), re.M), f'{option} is not enabled'
    addr, _ = symbol('__rt_init_bluepill_usb_cdc_init')
    assert syms['__rt_init_rti_board_end'][0] < addr < syms['__rt_init_finsh_system_init'][0], 'USB init order'
    init_fn, _ = symbol('bluepill_usb_cdc_init')
    assert struct.unpack_from('<I', image, addr - FLASH)[0] == init_fn | 1, 'USB component table pointer'
    calls('bluepill_usb_cdc_init', 'rt_thread_init', 'rt_thread_startup')
    calls('rt_hw_console_getchar', 'bluepill_usb_cdc_getchar')
    calls('rt_hw_console_output', 'bluepill_usb_cdc_output')
    calls('finsh_thread_entry', 'bluepill_usb_cdc_takeover')
    calls('bluepill_usb_cdc_thread', 'HAL_RCCEx_GetPeriphCLKFreq', 'rt_thread_mdelay',
          'tusb_rhport_init', 'tud_task_ext', 'tud_cdc_n_read', 'tud_cdc_n_write')
    worker = disasm('bluepill_usb_cdc_thread')
    pin_start = worker.index('0xf0000')  # GPIOA CRH PA12 mode/config mask
    assert '0x40010800' in worker and '0x02dc6c00' in worker, 'GPIOA/48 MHz literals'
    assert worker.index('0x1000') < pin_start < worker.index('0x20000') < worker.index('<rt_thread_mdelay>')
    assert worker.index('<rt_thread_mdelay>') < worker.index('0x800000') < worker.index('<tusb_rhport_init>')
    connect = disasm('dcd_connect')
    assert all(word in connect for word in ('0x40010800', '0xf0000', '0x40000')), 'PA12 float on attach'
    msp, = struct.unpack_from('<I', image)
    assert msp % 8 == 0, f'candidate reset MSP {msp:#010x} is not 8-byte aligned'
    forbidden = [s for s in syms if re.search(r'HAL_FLASH(_OB|Ex_OB|_Program|Ex_Erase)|rt_flash_(write|erase)', s)]
    assert not forbidden, forbidden
    return 'USB worker is a scheduled component; Nano console hooks route USB; no flash-programming APIs linked'


for title, fn in [('boot, Nano, MSH and UART', boot), ('binary/ELF and memory ranges', ranges),
                  ('native CDC ACM descriptors', descriptors), ('native USB IRQ vectors', usb_vectors),
                  ('Nano startup and USB console', integration)]:
    check(title, fn)
if failures:
    print(f'FAILED {len(failures)} check(s): {", ".join(failures)}')
    raise SystemExit(1)
print('All static image checks passed; hardware was not contacted.')
