"""Compile and run the Blue Pill aht20 command's FFF + Unity host suite."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile

SUITE = Path(__file__).resolve().parent
ROOT = SUITE.parents[1]
SOURCE = ROOT / 'workspace/rt-thread-temp/bsp/stm32/stm32f103-blue-pill/applications/aht20_once.c'
SCRATCH = ROOT.parents[1] / 'cache/scratch'
DEPS = ROOT / 'workspace/fff-unity-deps'
PINS = {
    'fff': ('https://github.com/meekrosoft/fff.git', '5111c61e1ef7848e3afd3550044a8cf4405f4199'),
    'Unity': ('https://github.com/ThrowTheSwitch/Unity.git', 'cbcd08fa7de711053a3deec6339ee89cad5d2697'),
}


def git(path, *args, capture=False):
    return subprocess.run(['git', '-C', str(path), *args], capture_output=capture,
                          check=True, text=True, timeout=90).stdout


def check_dependency(root, name, fetch):
    url, pin = PINS[name]
    path = root / name
    if not path.exists():
        if not fetch:
            raise SystemExit(f'Missing {name} at {path}; rerun with --fetch to retrieve the pinned checkout.')
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f'.fetch-{name}-', dir=root) as staging:
            checkout = Path(staging) / name
            checkout.mkdir()
            git(checkout, 'init', '-q')
            git(checkout, 'fetch', '--no-tags', '--depth=1', url, pin)
            git(checkout, 'checkout', '-q', '--detach', 'FETCH_HEAD')
            checkout.rename(path)

    top = Path(git(path, 'rev-parse', '--show-toplevel', capture=True).strip()).resolve()
    found = git(path, 'rev-parse', 'HEAD', capture=True).strip()
    dirty = git(path, 'status', '--porcelain', '--untracked-files=all', capture=True)
    if top != path.resolve() or found != pin or dirty:
        raise SystemExit(f'Refusing to build with a dirty or wrong-pin {name} checkout: {path}.')
    print(f'{name} {found}', flush=True)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default='gcc')
    parser.add_argument('--deps', type=Path, default=DEPS)
    parser.add_argument('--scratch', type=Path, default=SCRATCH)
    parser.add_argument('--source', type=Path, default=SOURCE, help='override only for fixture mutation tests')
    parser.add_argument('--fetch', action='store_true', help='fetch exact missing dependency revisions from GitHub')
    args = parser.parse_args()
    fff = check_dependency(args.deps.resolve(), 'fff', args.fetch)
    unity_src = check_dependency(args.deps.resolve(), 'Unity', args.fetch) / 'src'
    source = args.source.resolve(strict=True)
    print(f'AHT20 source SHA-256 {sha256(source.read_bytes()).hexdigest()}', flush=True)
    with tempfile.TemporaryDirectory(prefix='aht20-unity-', dir=args.scratch) as directory:
        exe = Path(directory) / 'test_aht20_once.exe'
        subprocess.run([args.cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-O2',
                        '-I', str(SUITE / 'include'), '-isystem', str(fff), '-isystem', str(unity_src),
                        str(source), str(SUITE / 'test_aht20_once.c'), str(unity_src / 'unity.c'),
                        '-o', str(exe)], check=True, timeout=60)
        return subprocess.run([str(exe)], check=False, timeout=10).returncode


if __name__ == '__main__':
    raise SystemExit(main())
