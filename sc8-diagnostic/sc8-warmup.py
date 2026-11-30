"""SC8 passive warm-up on the byte-matched Blue Pill image; no sensor TX or flash writes."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import time

HERE = Path(__file__).resolve().parent
BOARD = HERE.parent
CUBE = Path('E:/STM32/bin/STM32_Programmer_CLI.exe')
OPENOCD = Path('D:/Zephyr/zephyr-sdk-1.0.1/hosttools/openocd/bin/openocd.exe')

REFERENCE = BOARD / 'flashinfo-128k/rtthread-nano-msh-stm32f103c8-st-cdc-flashinfo-128k.bin'
CAPTURE = HERE / 'sc8-pa3-rx-only.tcl'
NAME = 'SC8-CO2-5K V1.4'


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def run(args, timeout):
    return subprocess.run([str(a) for a in args], capture_output=True, encoding='utf-8',
                          errors='replace', timeout=timeout)


def swd(args, operations):
    exe = args.openocd.resolve()
    return run([exe, '-s', exe.parent.parent / 'share/openocd/scripts', '-f', 'interface/stlink.cfg',
                '-c', f'adapter serial {args.serial}; transport select hla_swd', '-f', 'target/stm32f1x.cfg',
                '-c', f'adapter speed {args.speed_khz}; gdb_port disabled; tcl_port disabled; telnet_port disabled',
                '-c', 'init; ' + operations + '; shutdown'], 30)


def log(path, result):
    text = result.stdout + result.stderr
    with path.open('x', encoding='utf-8') as f:
        f.write(text)
    return text


class ConnectionUnavailable(RuntimeError):
    """A transient preflight attach/read failure; no capture was started."""


def check_openocd(result, text):
    if result.returncode or re.search(r'^Error:', text, re.M):
        raise RuntimeError('SWD command failed; see this round’s OpenOCD log. Restoration is not assumed.')


def wait_for_target(args, directory):
    deadline = time.monotonic() + args.wait_probe
    print(f'[{now()}] Waiting for ST-LINK {args.serial} and readable SWD; deadline {args.wait_probe}s.', flush=True)
    last = None
    attach_number = 0
    failed_attach = False
    while True:
        result = run([args.cube, '-l', 'st-link'], 12)
        text = result.stdout + result.stderr
        serials = re.findall(r'(?m)^\s*ST-LINK SN\s*:\s*([0-9A-Fa-f]+)\b', text)
        if serials != last:
            with (directory / 'probe.log').open('a', encoding='utf-8') as f:
                f.write(f'[{now()}]\n{text}\n')
            last = serials
        if [x.upper() for x in serials] == [args.serial]:
            attach_number += 1
            try:
                return verify_target(args, directory, attach_number)
            except ConnectionUnavailable:
                if not failed_attach:
                    print(f'[{now()}] ST-LINK enumerated but target has not passed read-only SWD preflight.', flush=True)
                failed_attach = True
        if time.monotonic() >= deadline:
            if failed_attach:
                raise RuntimeError('ST-LINK enumerated at least once, but SWD could not verify the target before timeout. No capture ran.')
            raise RuntimeError(f'Expected exactly one matching ST-LINK; listed serials: {serials!r}')
        time.sleep(min(3, max(0, deadline - time.monotonic())))


def verify_target(args, directory, attempt):
    reference = REFERENCE.read_bytes()
    snapshot = directory / f'target-baseline-{attempt:02}.bin'
    uploaded = swd(args, f'dump_image {{{snapshot.as_posix()}}} 0x08000000 {len(reference)}')
    text = log(directory / f'target-baseline-{attempt:02}.log', uploaded)
    if uploaded.returncode or re.search(r'^Error:', text, re.M) or not snapshot.is_file():
        raise ConnectionUnavailable('Read-only SWD preflight failed or generated no image.')
    uploaded_image = snapshot.read_bytes()
    if len(uploaded_image) != len(reference):
        raise ConnectionUnavailable('Read-only SWD preflight returned an incomplete image.')
    if uploaded_image != reference:
        raise RuntimeError('Installed Flash did not byte-match the approved flashinfo image; did not run RAM diagnostic.')
    return sha256(reference).hexdigest()


def decode(raw):
    frames, discarded, i = [], 0, 0
    while i + 16 <= len(raw):
        frame = raw[i:i+16]
        if frame[:2] == b'\x42\x4d' and (sum(frame[:15]) & 0xff) == frame[15]:
            frames.append({'hex': frame.hex(' ').upper(), 'co2_ppm': int.from_bytes(frame[6:8], 'big')})
            i += 16
        else:
            discarded += 1
            i += 1
    return frames, discarded + len(raw) - i


def take_sample(args, out, index):
    result = swd(args, f'source {{{CAPTURE.as_posix()}}}')
    text = log(out / f'capture-{index:02}.log', result)
    check_openocd(result, text)
    ticks = re.search(r'^RESTORED TICKS ([0-9a-f]{8}) ([0-9a-f]{8})', text, re.M)
    count = re.search(r'^USART2_RX_PA3 BAUD=9600 RECEIVED=(\d+) SR=', text, re.M)
    if not (ticks and count):
        raise RuntimeError('Capture markers or restoration readback missing.')
    tick0, tick1 = (int(x, 16) for x in ticks.groups())
    if tick1 <= tick0:
        raise RuntimeError('RT-Thread ticks did not progress during this sample.')
    payload = re.search(r'^SC8_RAW (.+)$', text, re.M)
    raw = bytes(int(x, 16) for x in payload[1].split()) if payload else b''
    if len(raw) != int(count[1]):
        raise RuntimeError('DMA byte count did not match the captured bytes.')
    frames, discarded = decode(raw)
    return {'tick_before': tick0, 'tick_after': tick1, 'capture_bytes': len(raw),
            'unparsed_bytes': discarded, 'frames': frames, 'volatile_state_restored': True}


def save(directory, report):
    dst = directory / 'summary.json'
    tmp = directory / 'summary.tmp'
    tmp.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    tmp.replace(dst)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--openocd', type=Path, default=OPENOCD)
    parser.add_argument('--cube', type=Path, default=CUBE)
    parser.add_argument('--serial', required=True, help='ST-LINK serial for the connected Blue Pill')
    parser.add_argument('--speed-khz', type=int, default=100)
    parser.add_argument('--wait-probe', type=int, default=125)
    parser.add_argument('--elapsed', type=int, default=600, help='seconds observed from first capture')
    parser.add_argument('--interval', type=int, default=60)
    args = parser.parse_args()
    args.serial = args.serial.upper()
    if not re.fullmatch(r'[0-9A-F]{24}', args.serial) or args.wait_probe < 0 or args.elapsed < 1 or args.interval < 10 or args.speed_khz < 1:
        parser.error('Need a valid ST-LINK serial, positive SWD clock/elapsed, interval >=10 and wait-probe >=0.')
    if not all(p.is_file() for p in (args.cube, args.openocd, REFERENCE, CAPTURE)):
        parser.error('Some programmer or reference files are missing.')
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {'model': NAME, 'opened_at': now(), 'planned_observation_s': args.elapsed,
              'baud': 9600, 'swd_khz': args.speed_khz, 'rx_pin': 'PA3/USART2_RX', 'within_spec_ppm': [400, 5000],
              'source_tcl_sha256': sha256(CAPTURE.read_bytes()).hexdigest(),
              'sensor_query_sent': False, 'flash_written': False, 'samples': [], 'status': 'waiting-for-probe'}
    save(out, report)
    try:
        report['installed_image_sha256'] = wait_for_target(args, out)
        report['status'] = 'sampling'
        start = time.monotonic()
        offsets = [*range(0, args.elapsed, args.interval), args.elapsed]
        for index, offset in enumerate(offsets):
            time.sleep(max(0, start + offset - time.monotonic()))
            t = time.monotonic() - start
            item = take_sample(args, out, index)
            item.update(index=index, elapsed_s=round(t, 2), completed_at=now())
            if report['samples'] and item['tick_before'] < report['samples'][-1]['tick_after']:
                raise RuntimeError('Target tick went backwards; continuity of this power-on series is unknown.')
            report['samples'].append(item)
            save(out, report)
            values = [f['co2_ppm'] for f in item['frames']]
            print(f'[{item["completed_at"]}] t={t:.1f}s, RT tick={item["tick_before"]}, frames={len(values)}, ppm={values}, unparsed={item["unparsed_bytes"]}', flush=True)
        report['status'] = 'completed'
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
        report['status'] = 'blocked'
        report['error'] = str(e)
        print(f'[{now()}] Blocked: {e}', flush=True)
    finally:
        report['finished_at'] = now()
        save(out, report)
        print(f'SC8 evidence: {out / "summary.json"}', flush=True)
    return 0 if report['status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
