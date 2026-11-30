"""Freeze Blue Pill USB candidate source patch/pins and publish verified artifacts."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

WORK = Path(__file__).resolve().parent
REPO = WORK / 'rt-thread-usb-cdc-candidate'
BSP_REL = Path('bsp/stm32/stm32f103-blue-pill')
BSP = REPO / BSP_REL
OPS = Path('E:/AI-Agent/Hermes/ops/rtthread-f103-blue-pill')
OUT = OPS / 'usb-cdc-candidate-20261128'
PREFIX = 'rtthread-v5.3.0-nano-msh-blue-pill-usb-cdc-candidate'
TINYUSB = WORK / 'tinyusb-0.20.0'


def run(*args, cwd=REPO, **kwargs):
    return subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)


def git(*args, cwd=REPO):
    return run('git', '-c', 'core.safecrlf=false', *args, cwd=cwd, check=True).stdout


def sha256(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def rels(b):
    return [Path(line.decode()) for line in b.split(b'\0') if line]


tracked = rels(git('diff', 'HEAD', '--name-only', '-z'))
new = rels(git('ls-files', '--others', '--exclude-standard', '-z'))
patch = git('diff', '--binary', 'HEAD')
for path in new:
    res = run('git', '-c', 'core.safecrlf=false', 'diff', '--no-index', '--binary', '--',
              '/dev/null', path.as_posix())
    assert res.returncode == 1 and res.stdout.startswith(b'diff --git'), (path, res.stderr)
    patch += res.stdout
patch_path = OUT / 'usb-cdc-full-from-rtthread-v5.3.0.patch'
patch_path.write_bytes(patch)
git('apply', '--check', '--reverse', str(patch_path))
index = WORK / 'usb-cdc-review.index'
index.unlink(missing_ok=True)
env = dict(os.environ, GIT_INDEX_FILE=str(index))
run('git', 'read-tree', 'HEAD', env=env, check=True)
run('git', 'apply', '--cached', '--check', str(patch_path), env=env, check=True)
index.unlink()

assert git('rev-parse', 'HEAD').strip() == b'99428a1e7f7447955aa860f7c969273a12095b8f'
assert git('rev-parse', 'HEAD', cwd=TINYUSB).strip() == b'3af1bec1a9161ee8dec29487831f7ac7ade9e189'
assert not git('status', '--porcelain', cwd=TINYUSB)
pins = {}
for dep in [TINYUSB, *sorted((BSP / 'packages').glob('*-latest'))]:
    assert not git('status', '--porcelain', cwd=dep), dep
    pins[dep.name] = {'commit': git('rev-parse', 'HEAD', cwd=dep).decode().strip(),
                      'remote': git('remote', 'get-url', 'origin', cwd=dep).decode().strip()}

manifest = {'rt_thread_head': git('rev-parse', 'HEAD').decode().strip(),
            'source_date_epoch': int(git('show', '-s', '--format=%ct', 'HEAD')),
            'patch_sha256': sha256(patch_path), 'dependencies': pins, 'source_files': {}}
for i in sorted(tracked + new + [BSP_REL/'packages'/p for p in ['SConscript', 'Kconfig']]):
    manifest['source_files'][i.as_posix()] = sha256(REPO/i)
manifest['tinyusb_translation_units'] = {}
for unit in ('tusb.c', 'common/tusb_fifo.c', 'device/usbd.c', 'device/usbd_control.c',
             'class/cdc/cdc_device.c', 'portable/st/stm32_fsdev/dcd_stm32_fsdev.c'):
    manifest['tinyusb_translation_units'][unit] = sha256(TINYUSB/'src'/unit)

before = {
    'rtthread-v5.3.0-blue-pill-64k.bin': 'f6afa0db3ff7193f69f6d23d59f754d6fb0244795d11cc72cc667a5dfece9b92',
    'rtthread-v5.3.0-nano-msh-blue-pill.bin': '8bf1c75218e2856b46058377b7f5cb1bf6d7f85c1dd65768d0f5a599c92e8f4d',
    'rtthread-v5.3.0-nano-msh-blue-pill-crt-fixed.bin': '93c7288bbe2703d94799f4770f49d6481bdfb39b951771a30139fe81fbec8146',
}
assert before == {name:sha256(OPS/name) for name in before}
manifest['unchanged_baseline_bins'] = before
inputs = {
    PREFIX+'.bin': BSP/'rtthread.bin', PREFIX+'.elf': BSP/'rt-thread.elf',
    PREFIX+'.map': BSP/'rt-thread.map', 'baseline-nano-crt-fixed.elf': WORK/'rt-thread'/BSP_REL/'rt-thread.elf',
    'baseline-nano-rtconfig.h': WORK/'rt-thread'/BSP_REL/'rtconfig.h',
    'usb-cdc-rtconfig.h': BSP/'rtconfig.h', 'usb-cdc.config': BSP/'.config',
    'verify_usb_cdc_candidate.py': WORK/'verify_usb_cdc_candidate.py',
    'packages.Kconfig': BSP/'packages/Kconfig', 'packages.SConscript': BSP/'packages/SConscript',
    'TinyUSB-LICENSE.txt': TINYUSB/'LICENSE',
}
for name, src in inputs.items():
    dst = OUT/name
    dst.write_bytes(src.read_bytes())
    assert sha256(dst) == sha256(src), dst

manifest['artifacts'] = {name: {'sha256': sha256(OUT/name), 'size': (OUT/name).stat().st_size}
                         for name in inputs}
manifest_path = OUT / 'usb-cdc-build-inputs.json'
manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True)+'\n', encoding='utf-8')
print(patch_path, manifest['patch_sha256'])
print(manifest_path, sha256(manifest_path))
for name, rec in manifest['artifacts'].items():
    print(rec['sha256'], rec['size'], OUT/name)
