"""Freeze and inspect the exact air release ELF/BIN before Renode; never touches SWD."""
import difflib
import json
import shutil
import struct
import tempfile
from pathlib import Path

from verify_sensor_image import BSP, OPS, SCRATCH, digest, exports, symbols, tool

OUT = OPS / 'air'
NAME = 'rtthread-blue-pill-air'
BASE = OPS / 'sc8-aht20/rtthread-blue-pill-st-cdc-sc8-aht20.elf'
MOVED = {'applications/aht20_once.c': 'applications/drivers/aht20.c',
         'applications/sc8_co2_once.c': 'applications/drivers/sc8.c'}
NEW = ('applications/drivers/aht20.h', 'applications/drivers/sc8.h',
       'applications/environment/env_classify.c', 'applications/environment/env_classify.h',
       'applications/environment/env_service.c', 'applications/environment/env_service.h',
       'applications/commands/env_cmd.c')
BUILD = 'applications/SConscript'
CDC = ('st_usb_cdc/st_cdc_console.c', 'st_usb_cdc/st_cdc_console.h')
UNCHANGED = ('applications/aht20_hw/aht20_hw.c', 'applications/aht20_hw/SConscript',
             'packages/stm32f1_hal_driver-latest/Src/stm32f1xx_hal_i2c.c')


def frozen_copy(source, dest):
    if not dest.exists():
        shutil.copyfile(source, dest)
    assert digest(source) == digest(dest), f'{dest} already frozen at different bytes'
    return {'file': dest.name, 'sha256': digest(dest)}


def main():
    old_receipt = json.loads((BASE.parent/'image-verification.json').read_text(encoding='utf-8'))
    assert digest(BASE) == old_receipt['artifacts']['elf']['sha256']
    assert all(digest(BSP/p) == old_receipt['input_sha256'][p] for p in UNCHANGED)
    current = BSP/'rt-thread.elf'
    binary = BSP/'rtthread.bin'
    old, new = symbols(BASE), symbols(current)
    assert exports(new) == (exports(old) - {'sc8', 'aht20'}) | {'air'}, sorted(exports(new))
    for s in ('air', 'aht20_hw', 'env_sample_once', 'env_classify', 'aht20_read', 'sc8_read_ppm',
              'msh_exec', 'bluepill_st_cdc_console_output', 'bluepill_st_cdc_handoff_pending',
              'rt_hw_console_getchar'):
        assert 0x08000000 <= new[s] < 0x08010000, s
    for s in ('_sbss', '__bss_end', 'st_cdc_rx_queue', 'st_cdc_tx_queue'):
        assert new[s] == old[s], s
    sp, reset = struct.unpack_from('<II', binary.read_bytes())
    assert 0x20000000 < sp <= 0x20005000 and not sp % 8
    assert reset == (new['Reset_Handler'] | 1) and binary.stat().st_size <= 65536
    with tempfile.TemporaryDirectory(prefix='blue-pill-air-', dir=SCRATCH) as tmp:
        derived = Path(tmp)/'derived.bin'
        tool('objcopy', '-O', 'binary', current, derived)
        assert derived.read_bytes() == binary.read_bytes(), 'ELF/BIN load image differs'
    # Prove the on-wire/CRC portions of both extracted drivers did not change.
    first = (OUT/'driver-baseline/aht20_once.c').read_text(encoding='utf-8')
    second = (OUT/'driver-baseline/sc8_co2_once.c').read_text(encoding='utf-8')
    assert first[first.index('#define AHT20_ADDRESS'):first.index('static int aht20(int')] in (BSP/MOVED['applications/aht20_once.c']).read_text()
    assert second[second.index('#define SC8_TX_TIMEOUT_MS'):second.index('static int sc8(int')] in (BSP/MOVED['applications/sc8_co2_once.c']).read_text()
    for p in MOVED:
        assert not (BSP/p).exists() and digest(OUT/'driver-baseline'/Path(p).name) == old_receipt['input_sha256'][p]
    # Record additions/removals explicitly on this BSP (not a Git checkout).
    review = OUT/'review-inputs'
    review.mkdir(exist_ok=True)
    former_build = (BSP/BUILD).read_text().replace("Glob('*.c') + Glob('drivers/*.c') + Glob('environment/*.c') + Glob('commands/*.c')", "Glob('*.c')", 1)
    changes = {p: ((OUT/'driver-baseline'/Path(p).name).read_text(), '') for p in MOVED}
    changes.update({p: ('', (BSP/p).read_text()) for p in (*MOVED.values(), *NEW)})
    changes[BUILD] = (former_build, (BSP/BUILD).read_text())
    changes.update({p: ((OUT/'driver-baseline'/Path(p).name).read_text(), (BSP/p).read_text()) for p in CDC})
    patch = ''.join(''.join(difflib.unified_diff(a.splitlines(keepends=True), b.splitlines(keepends=True),
                                                'a/'+p if a else '/dev/null', 'b/'+p if b else '/dev/null'))
                    for p,(a,b) in changes.items())
    (review/'changes.diff').write_text(patch, encoding='utf-8', newline='\n')
    symbols_checked = {'exports': sorted(exports(new)), 'reset': hex(reset),
                       'static_sram_end': hex(new['__bss_end'])}
    summary = {'baseline_elf_sha256': digest(BASE),
               'artifacts': {'elf': frozen_copy(current, OUT/(NAME+'.elf')),
                             'bin': frozen_copy(binary, OUT/(NAME+'.bin'))},
               'bin_bytes': binary.stat().st_size, 'build_symbols': symbols_checked,
               'removed_source_sha256': {p: old_receipt['input_sha256'][p] for p in MOVED},
               'input_sha256': {p: digest(BSP/p) for p in (*MOVED.values(), *NEW, BUILD, *CDC, *UNCHANGED)},
               'scope': 'build and linked image only; not installed'}
    (OUT/'image-verification.json').write_text(json.dumps(summary, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
