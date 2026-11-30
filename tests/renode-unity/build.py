"""Build a separate ARM/RT-Thread Unity test ELF; never run or flash the physical board."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
OPS = HERE.parents[1]
WORKSPACE = OPS / 'workspace'
RTT = WORKSPACE / 'rt-thread-temp'
BSP = RTT / 'bsp/stm32/stm32f103-blue-pill'
TOOLS = WORKSPACE / 'toolchain/bin'
PYTHON = WORKSPACE / '.venv/Scripts/python.exe'
SCRATCH = Path(os.environ.get('HERMES_HOME', 'E:/AI-Agent/Hermes')) / 'cache/scratch'
UNITY = WORKSPACE / 'fff-unity-deps/Unity'
UNITY_COMMIT = 'cbcd08fa7de711053a3deec6339ee89cad5d2697'
UNITY_URL = 'https://github.com/ThrowTheSwitch/Unity.git'
NAME = 'rtthread-blue-pill-aht20-unity-renode.elf'


def git(path, *args):
    return subprocess.check_output(['git', '-C', str(path), *args], text=True, timeout=90).strip()


def unity_checkout(path, fetch):
    if not path.exists() and fetch:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.fetch-unity-', dir=path.parent) as tmp:
            project = Path(tmp) / 'Unity'
            project.mkdir()
            git(project, 'init', '-q')
            git(project, 'fetch', '--no-tags', '--depth=1', UNITY_URL, UNITY_COMMIT)
            git(project, 'checkout', '-q', '--detach', 'FETCH_HEAD')
            project.rename(path)
    if not path.is_dir():
        raise SystemExit(f'Unity checkout missing at {path}; use --fetch.')
    if (Path(git(path, 'rev-parse', '--show-toplevel')).resolve() != path.resolve()
            or git(path, 'rev-parse', 'HEAD') != UNITY_COMMIT
            or git(path, 'status', '--porcelain', '--untracked-files=all')):
        raise SystemExit(f'Refusing dirty or wrong-pin Unity at {path}.')
    return path / 'src'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def stage_bsp(work, unity_src):
    stage = work / BSP.name
    shutil.copytree(BSP, stage, ignore=shutil.ignore_patterns(
        'build', '.git', '__pycache__', '.sconsign.*', 'rt-thread.elf',
        'rt-thread.map', 'rt-thread.hex', 'rtthread.bin', 'compile_commands.json'))
    build = stage / 'SConstruct'
    text = build.read_text(encoding='utf-8')
    original = "libraries_path_prefix = os.path.dirname(SDK_ROOT) + '/libraries'"
    if text.count(original) != 1:
        raise RuntimeError('BSP SConstruct no longer has the expected library path rule.')
    build.write_text(text.replace(original, "libraries_path_prefix = os.path.join(RTT_ROOT, 'bsp', 'stm32', 'libraries')"), encoding='utf-8')
    app = stage / 'applications/renode_unity'
    sim_unity = app / 'unity'
    sim_unity.mkdir(parents=True)
    for name in ('SConscript', 'test_aht20.c', 'unity_config.h'):
        shutil.copyfile(HERE / name, app / name)
    for name in ('unity.c', 'unity.h', 'unity_internals.h'):
        shutil.copyfile(unity_src / name, sim_unity / name)
    return stage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unity', type=Path, default=UNITY)
    parser.add_argument('--fetch', action='store_true', help='fetch exact Unity revision if absent')
    parser.add_argument('--out', type=Path, default=OPS / 'aht20-one-shot/renode-unity')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    unity_src = unity_checkout(args.unity.resolve(), args.fetch)
    env = dict(os.environ, RTT_ROOT=str(RTT), RTT_EXEC_PATH=str(TOOLS), SOURCE_DATE_EPOCH='1789034083')
    with tempfile.TemporaryDirectory(prefix='blue-pill-unity-', dir=SCRATCH) as tmp:
        stage = stage_bsp(Path(tmp), unity_src)
        proc = subprocess.run([str(PYTHON), '-m', 'SCons', '-j', '8'], cwd=stage,
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding='utf-8', errors='replace', timeout=240)
        (out / 'build.log').write_text(proc.stdout, encoding='utf-8')
        print(proc.stdout[-5500:], end='')
        proc.check_returncode()
        image = stage / 'rt-thread.elf'
        nm = subprocess.check_output([str(TOOLS/'arm-none-eabi-nm.exe'), '--defined-only', str(image)], text=True)
        names = set(re.findall(r'^\w+ [A-Za-z] (\S+)$', nm, re.M))
        required = {'msh_exec', '__fsym_aht20', '__fsym_aht20_unity', 'UnityBegin', 'UnityEnd',
                    'HAL_GPIO_ReadPin', 'HAL_GPIO_WritePin', 'rt_thread_mdelay', '__wrap_bluepill_st_cdc_console_output'}
        if not required <= names:
            raise RuntimeError(f'Test ELF missing symbols: {sorted(required - names)}')
        destination = out / NAME
        shutil.copyfile(image, destination)
        sha = digest(destination)
        if sha != digest(image):
            raise RuntimeError('Test ELF copy mismatch.')
        source = BSP / 'applications/aht20_once.c'
        if digest(source) != digest(stage / 'applications/aht20_once.c'):
            raise RuntimeError('Production aht20 source changed during isolated build.')
        manifest = {'unity_commit': UNITY_COMMIT, 'test_elf': NAME, 'test_elf_sha256': sha,
                    'aht20_source_sha256': digest(source), 'suite_sha256': digest(HERE / 'test_aht20.c'),
                    'physical_board_touched': False}
        (out / 'build-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(f'Test ELF: {destination}\nSHA-256: {sha}')


if __name__ == '__main__':
    main()
