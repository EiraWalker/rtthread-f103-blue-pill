"""Refresh the Blue Pill clangd database without building or flashing."""
import argparse
import ctypes
import json
import os
import shutil
import subprocess
import tempfile
from ctypes import wintypes
from pathlib import Path

root = Path(__file__).resolve().parent
snapshot = root / 'rt-thread'
workspace = root.parent / 'workspace/rt-thread-temp'
bsp_path = Path('bsp/stm32/stm32f103-blue-pill')
bsp = snapshot / bsp_path
workspace_bsp = workspace / bsp_path
newlib = root / 'arm-newlib/include'
clang = Path('D:/LLVM/bin/clang.exe')
artifacts = {'die_temperature.c': root.parent / 'archive/temperature-one-shot/die_temperature.c',
             'flashinfo.c': root.parent / 'archive/flashinfo/flashinfo.c'}
win_split = ctypes.windll.shell32.CommandLineToArgvW
win_split.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
win_split.restype = ctypes.POINTER(wintypes.LPWSTR)
free = ctypes.windll.kernel32.LocalFree
free.argtypes = (ctypes.c_void_p,)
free.restype = ctypes.c_void_p


def windows_argv(line):
    count = ctypes.c_int()
    ptr = win_split(line, ctypes.byref(count))
    if not ptr:
        raise OSError(f'Could not parse: {line}')
    try:
        return [ptr[i] for i in range(count.value)]
    finally:
        free(ptr)


def entry(file, flags, directory=bsp):
    return {'directory': directory.as_posix(), 'file': file.as_posix(),
            'arguments': [clang.as_posix(), '--target=arm-none-eabi', '-isystem',
                          newlib.as_posix(), *flags, file.as_posix()]}


def capture():
    scratch = root.parents[2] / 'cache' / 'scratch'
    with tempfile.TemporaryDirectory(prefix='blue-pill-clangd-', dir=scratch) as temp:
        clone = Path(temp) / 'rt-thread'
        shutil.copytree(workspace, clone, ignore=shutil.ignore_patterns(
            '.git', 'build', '__pycache__', '.sconsign.dblite', 'rt-thread.elf',
            'rt-thread.hex', 'rt-thread.map', 'rtthread.bin'))
        env = dict(os.environ, RTT_ROOT=str(clone), RTT_EXEC_PATH=str(workspace.parent / 'toolchain/bin'))
        result = subprocess.run([workspace.parent / '.venv/Scripts/python.exe', '-m', 'SCons',
                                 '-n', '--verbose', '-j', '1'], cwd=clone / bsp_path, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding='utf-8', errors='replace', timeout=90)
        if result.returncode:
            raise SystemExit(result.stdout)
        return result.stdout.replace(str(clone), str(snapshot)).replace(clone.as_posix(), snapshot.as_posix())


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--capture', action='store_true', help='Get fresh SCons commands in an isolated scratch copy')
options = parser.parse_args()
log = root / 'scons-dry-run.log'
log_text = capture() if options.capture else log.read_text(encoding='utf-8')
assert clang.is_file() and (newlib / 'stdint.h').is_file()
records = []
application_flags = {}
for line in log_text.splitlines():
    if not line.startswith(('arm-none-eabi-gcc ', 'arm-none-eabi-gcc.exe ')):
        continue
    argv = windows_argv(line)
    if Path(argv[-1]).suffix.lower() != '.c':
        continue
    _, out, _, *args, relative_source = argv
    path = (bsp / relative_source).resolve()
    assert out == '-o' and '-c' in args and '-mcpu=cortex-m3' in args, line
    if path.parent == bsp / 'applications':
        assert '-DSTM32F103xB' in args and '-DUSE_HAL_DRIVER' in args, line
        application_flags[path.name] = args
        live = workspace_bsp / 'applications' / path.name
        live_flags = [arg.replace(str(snapshot), str(workspace))
                      .replace(snapshot.as_posix(), workspace.as_posix()) for arg in args]
        records.append(entry(live.resolve(strict=True), live_flags, workspace_bsp))
        if path.name in artifacts:
            records.append(entry(artifacts[path.name].resolve(strict=True), args))
    elif not path.is_file():
        raise FileNotFoundError(path)
    if path.is_file():
        records.append(entry(path, args))

expected = {path.name for path in (workspace_bsp / 'applications').glob('*.c')}
if set(application_flags) != expected:
    raise SystemExit(f'SCons application list is stale: missing={expected - set(application_flags)}, '
                     f'extra={set(application_flags) - expected}; refresh the dry run')
assert len({item['file'].casefold() for item in records}) == len(records)
out = root / 'compile_commands.json'
next_file = out.with_suffix('.json.pending')
next_file.write_text(json.dumps(records, indent=2) + '\n', encoding='utf-8', newline='\n')
os.replace(next_file, out)
if options.capture:
    next_log = log.with_suffix('.log.pending')
    next_log.write_text(log_text, encoding='utf-8', newline='\n')
    os.replace(next_log, log)
print(f'{len(records)} actual C compilation entries and source aliases -> {out}')
