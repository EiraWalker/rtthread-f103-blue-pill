#!/usr/bin/env python3
"""Cross-build separate SC8/Unity ARM ELF in an isolated copy of the current BSP."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PRIOR = HERE.parent / 'renode-unity'
spec = importlib.util.spec_from_file_location('prior_unity_build', PRIOR / 'build.py')
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
NAME = 'rtthread-blue-pill-sc8-unity-renode.elf'


def stage_bsp(bsp, stage, unity_src):
    shutil.copytree(bsp, stage, ignore=shutil.ignore_patterns(
        'build', '.git', '__pycache__', '.sconsign.*', 'rt-thread.elf', 'rt-thread.map',
        'rt-thread.hex', 'rtthread.bin', 'compile_commands.json'))
    build = stage / 'SConstruct'
    text = build.read_text(encoding='utf-8')
    original = "libraries_path_prefix = os.path.dirname(SDK_ROOT) + '/libraries'"
    if text.count(original) != 1:
        raise ValueError('BSP SConstruct no longer has the expected library path rule')
    build.write_text(text.replace(original, "libraries_path_prefix = os.path.join(RTT_ROOT, 'bsp', 'stm32', 'libraries')"), encoding='utf-8')
    app = stage / 'applications/renode_sc8_unity'
    unity = app / 'unity'
    unity.mkdir(parents=True)
    sources = {'SConscript': HERE / 'SConscript', 'test_sc8.c': HERE / 'test_sc8.c',
               'unity_config.h': PRIOR / 'unity_config.h',
               **{f'unity/{name}': unity_src / name for name in ('unity.c', 'unity.h', 'unity_internals.h')}}
    for name, path in sources.items():
        shutil.copyfile(path, app / name)
    return sources


def build(bsp, unity_src, out):
    out.mkdir(parents=True, exist_ok=False)
    sources = sorted((*bsp.glob('applications/*.c'), *bsp.glob('board/**/*.c'), *bsp.glob('board/**/*.h'),
                      bsp / '.config', bsp / 'rtconfig.h', bsp / 'rtconfig.py', bsp / 'SConstruct'))
    inputs_sha = {p.relative_to(bsp).as_posix(): base.digest(p) for p in sources}
    env_overrides = dict(RTT_ROOT=str(base.RTT), RTT_EXEC_PATH=str(base.TOOLS), SOURCE_DATE_EPOCH='1789034083')
    cmd = [str(base.PYTHON), '-m', 'SCons', '-j', '8']
    with tempfile.TemporaryDirectory(prefix='blue-pill-sc8-unity-', dir=base.SCRATCH) as tmp:
        stage = Path(tmp) / bsp.name
        suite = stage_bsp(bsp, stage, unity_src)
        stage_config_hash = base.digest(stage / 'SConstruct')
        process = subprocess.run(cmd, cwd=stage, env=dict(os.environ, **env_overrides), stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, timeout=240)
        (out / 'build.log').write_bytes(process.stdout)
        if process.returncode:
            print(process.stdout[-7500:].decode('utf-8', errors='replace'), file=sys.stderr)
        process.check_returncode()
        image = stage / 'rt-thread.elf'
        nm_cmd = [str(base.TOOLS / 'arm-none-eabi-nm.exe'), '--defined-only', str(image)]
        nm = subprocess.check_output(nm_cmd, text=True, timeout=15)
        (out / 'symbols.txt').write_text(nm, encoding='utf-8')
        names = set(re.findall(r'^\w+ [A-Za-z] (\S+)$', nm, re.M))
        required = {'msh_exec', '__fsym_sc8', '__fsym_aht20', '__fsym_sc8_unity', 'UnityBegin', 'UnityEnd',
                    'rt_thread_mdelay', '__wrap_bluepill_st_cdc_console_output'}
        if not required <= names:
            raise ValueError(f'Test ELF missing symbols: {sorted(required - names)}')
        for path, digest in inputs_sha.items():
            if base.digest(bsp / path) != digest or (path != 'SConstruct' and base.digest(stage / path) != digest):
                raise ValueError(f'BSP file changed during isolated build: {path}')
        suite_sha = {name: base.digest(path) for name, path in suite.items()}
        if any(base.digest(stage / 'applications/renode_sc8_unity' / name) != sha for name, sha in suite_sha.items()):
            raise ValueError('Test source changed during isolated build')
        destination = out / NAME
        shutil.copyfile(image, destination)
        elf_sha = base.digest(destination)
        if elf_sha != base.digest(image):
            raise ValueError('Copied Unity ELF differs from the linked file')
        manifest = dict(unity_commit=base.UNITY_COMMIT, build_command=cmd, build_env_overrides=env_overrides,
                        staged_path=str(stage), nm_command=nm_cmd, invocation=[sys.executable, *sys.argv],
                        test_elf=NAME, test_elf_sha256=elf_sha, bsp=str(bsp), bsp_inputs_sha256=inputs_sha,
                        staged_SConstruct_sha256=stage_config_hash, suite_inputs_sha256=suite_sha,
                        builder_sha256=base.digest(Path(__file__)), physical_board_touched=False,
                        evidence_sha256={p.name: base.digest(p) for p in (out / 'build.log', out / 'symbols.txt')})
        (out / 'build-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(f'Target Unity ELF: {destination}\nSHA-256: {elf_sha}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bsp', type=Path, default=base.BSP)
    parser.add_argument('--unity', type=Path, default=base.UNITY)
    parser.add_argument('--fetch', action='store_true')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        build(args.bsp.resolve(), base.unity_checkout(args.unity.resolve(), args.fetch), args.out.resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
