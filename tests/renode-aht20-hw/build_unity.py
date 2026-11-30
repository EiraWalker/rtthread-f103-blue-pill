#!/usr/bin/env python3
"""Build the separate Cortex-M3 AHT20 hardware Unity ELF without modifying the BSP."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
OLD_BUILD = HERE.parent / 'renode-unity'
sys.path.insert(0, str(OLD_BUILD))
import build as shared
from run import BUILD_NAME, OUT


def build(out, unity_src):
    originals = [shared.BSP / 'applications/aht20_once.c',
                 shared.BSP / 'applications/aht20_hw/aht20_hw.c',
                 shared.BSP / 'applications/aht20_hw/SConscript',
                 shared.BSP / 'packages/stm32f1_hal_driver-latest/Src/stm32f1xx_hal_i2c.c']
    original_hashes = {p.relative_to(shared.BSP).as_posix(): shared.digest(p) for p in originals}
    env = dict(os.environ, RTT_ROOT=str(shared.RTT), RTT_EXEC_PATH=str(shared.TOOLS), SOURCE_DATE_EPOCH='1789034083')
    with tempfile.TemporaryDirectory(prefix='blue-pill-aht20-hw-unity-', dir=shared.SCRATCH) as work:
        stage = shared.stage_bsp(Path(work), unity_src)
        app = stage / 'applications/renode_unity'
        (app / 'test_aht20.c').unlink()
        for name in ('SConscript', 'test_aht20_hw.c'):
            shutil.copyfile(HERE / name, app / name)
        command = [str(shared.PYTHON), '-m', 'SCons', '-j', '8']
        with (out / 'build.log').open('wb') as log:
            subprocess.run(command, cwd=stage, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=240, check=True)
        print('\n'.join((out / 'build.log').read_text(encoding='utf-8', errors='replace').splitlines()[-12:]))
        image = stage / 'rt-thread.elf'
        nm = subprocess.check_output([str(shared.TOOLS / 'arm-none-eabi-nm.exe'), '--defined-only', str(image)], text=True)
        names = set(re.findall(r'^\w+ [A-Za-z] (\S+)$', nm, re.M))
        required = {'msh_exec', '__fsym_aht20', '__fsym_aht20_hw', '__fsym_aht20_hw_unity', 'UnityBegin', 'UnityEnd',
                    'HAL_I2C_Init', 'HAL_I2C_Master_Receive', 'HAL_I2C_Master_Transmit', '__wrap_bluepill_st_cdc_console_output'}
        if not required <= names:
            raise ValueError(f'Unity ELF missing symbols: {sorted(required - names)}')
        for p, sha in original_hashes.items():
            if shared.digest(stage / p) != sha or shared.digest(shared.BSP / p) != sha:
                raise ValueError(f'Original input changed during test build: {p}')
        shutil.copyfile(image, out / BUILD_NAME)
        shutil.copyfile(stage / 'rtthread.bin', out / Path(BUILD_NAME).with_suffix('.bin'))
        elf_sha = shared.digest(out / BUILD_NAME)
        if elf_sha != shared.digest(image):
            raise ValueError('Copy of Unity ELF did not verify')
    manifest = {'unity_commit': shared.UNITY_COMMIT, 'test_elf': BUILD_NAME, 'test_elf_sha256': elf_sha,
                'test_bin_sha256': shared.digest(out / Path(BUILD_NAME).with_suffix('.bin')),
                'production_source_sha256': original_hashes, 'suite_sha256': shared.digest(HERE / 'test_aht20_hw.c'),
                'physical_board_touched': False}
    (out / 'build-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(f'Unity ELF: {out / BUILD_NAME}\nSHA-256: {elf_sha}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unity', type=Path, default=shared.UNITY)
    parser.add_argument('--fetch', action='store_true', help='Fetch exact Unity revision if absent')
    parser.add_argument('--out', type=Path, default=OUT / 'unity-build')
    args = parser.parse_args()
    out = args.out.resolve()
    try:
        out.mkdir(parents=True, exist_ok=False)
        build(out, shared.unity_checkout(args.unity.resolve(), args.fetch))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}\nBuild directory: {out}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
