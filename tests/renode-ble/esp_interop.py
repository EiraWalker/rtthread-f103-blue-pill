"""Build and exercise the production ESP DX32 bridge against Renode captures.

Run `prepare` first, feed ffe1-air-status.bin into the Renode gate, then run
`check` with the same build directory and that Renode evidence directory.
"""
import argparse
from hashlib import sha256
import json
from itertools import accumulate
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from receiver_notifications import export, PHASES, STATUS_PHASE, TELEMETRY_PHASES

HERE = Path(__file__).resolve().parent
SDK = ('esp_random.h', 'esp_timer.h', 'freertos/FreeRTOS.h', 'freertos/task.h',
       'host/ble_hs.h', 'host/ble_sm.h', 'host/ble_store.h', 'nimble/nimble_port.h')
REQUEST = b'air ble status\r'
REQUEST_FILE = 'ffe1-air-status.bin'
CLAIM = b'\x1d'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def execute(exe, *args):
    return subprocess.check_output([str(exe), *map(str, args)], timeout=20)


def prepare(esp, out, compiler):
    out.mkdir(parents=True, exist_ok=False)
    sdk = out / 'include'
    for name in SDK:
        p = sdk / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('#include "dx32_fake_sdk.h"\n', encoding='ascii')
    sources = ('main/dx32_bridge.c', 'main/dx32_bridge.h', 'main/ble_console.h',
               'tests/dx32_contract.c', 'tests/dx32_fake_sdk.h')
    frozen = out / 'esp-source'
    original_digests = {p: digest(esp / p) for p in sources}
    for p, sha in original_digests.items():
        target = frozen / p
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(esp / p, target)
        require(digest(target) == digest(esp / p) == sha, f'ESP input changed during snapshot: {p}')
    require(all(digest(esp / p) == sha for p, sha in original_digests.items()), 'ESP snapshot inputs changed')
    probe = HERE / 'esp_bridge_probe.c'
    paths = {str(p): digest(p) for p in (*(frozen / p for p in sources), probe, Path(__file__).resolve(), HERE / 'receiver_notifications.py')}
    exe = out / ('esp_bridge_probe.exe' if os.name == 'nt' else 'esp_bridge_probe')
    command = [compiler, '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
               '-I', str(sdk), '-I', str(frozen / 'main'), '-I', str(frozen / 'tests'),
               str(frozen / sources[0]), str(probe), '-o', str(exe)]
    subprocess.run(command, check=True, timeout=60)
    require(all(digest(Path(p)) == h for p, h in paths.items()), 'Production ESP/test inputs changed during build')
    request = execute(exe, 'request')
    claim = execute(exe, 'request', CLAIM.decode('ascii'))
    require(request == REQUEST and claim == CLAIM, 'ESP bridge did not emit expected FFE1 bytes')
    (out / REQUEST_FILE).write_bytes(request)
    (out / 'ffe1-claim.bin').write_bytes(claim)
    (out / 'esp-build.json').write_text(json.dumps(dict(executable=exe.name, executable_sha256=digest(exe),
        esp_source_root=str(esp), esp_source_sha256=original_digests, input_sha256=paths,
        command=command, request_sha256=digest(out / REQUEST_FILE),
        claim_sha256=digest(out / 'ffe1-claim.bin')), indent=2) + '\n', encoding='utf-8')
    print(f'ESP production bridge emitted FFE1 claim and air status request: {out}')


def check(build, evidence):
    build_info = json.loads((build / 'esp-build.json').read_bytes())
    summary = json.loads((evidence / 'summary.json').read_bytes())
    exe = build / build_info['executable']
    require(digest(exe) == build_info['executable_sha256'], 'ESP bridge test binary drifted')
    require(all(digest(Path(p)) == h for p, h in build_info['input_sha256'].items()), 'ESP bridge inputs drifted')
    request = build / REQUEST_FILE
    require(digest(request) == build_info['request_sha256'], 'ESP command bytes drifted')
    claim = build / 'ffe1-claim.bin'
    require(digest(claim) == build_info['claim_sha256'], 'ESP claim bytes drifted')
    script = (evidence / 'run.resc').read_text(encoding='utf-8')
    require(digest(evidence / 'run.resc') == summary['evidence_sha256']['run.resc'], 'Renode script drifted')
    # Verify the gate consumed the external request; a default literal
    # request with identical bytes is not evidence of the outbound ESP path.
    argv = summary.get('runner_command', [])
    try:
        request_arg = Path(argv[argv.index('--remote-air-command-file') + 1]).resolve()
    except (IndexError, ValueError) as error:
        raise ValueError('Renode run must be invoked with the ESP FFE1 output file') from error
    require(request_arg == request.resolve(), 'Renode consumed a different input file')
    outbound = summary['remote_air_command']
    require(Path(outbound['source']).resolve() == request.resolve() and
            digest(evidence / outbound['snapshot']) == outbound['sha256'] == build_info['request_sha256'] and
            outbound['injected_phases'] == [STATUS_PHASE], 'Renode command snapshot or injection phases differ')

    def ingress(phase, ports):
        _, begin, body = script.partition(f'sysbus.sc8Peer Observe "{phase}"\n')
        steps, end, _ = body.partition('sysbus.sc8Peer Report\n')
        require(begin and end, f'Missing Renode script checkpoint: {phase}')
        return bytes.fromhex(' '.join(re.findall(rf'(?m)^sysbus\.usart{ports} WriteChar 0x([0-9a-f]{{2}})$', steps)))

    require(ingress(STATUS_PHASE, '3') == request.read_bytes(), 'Renode did not inject the ESP status bytes at UART3')
    require(ingress('remote-claim-ble', '3') == claim.read_bytes(), 'MSH claim at UART3 differs from ESP claim bytes')
    events = list(export(evidence))
    report = {}
    expected = {'periodic-air-ready': (2, 2264, 2451, 522),
                'periodic-air-bad-crc': (3, None, None, 522),
                'periodic-air-recovery': (5, -1250, 7500, 522)}
    case_reports = {case['name']: case for case in summary['cases']}
    for phase in PHASES:
        blocks = [bytes.fromhex(item['hex']) for item in events if item['phase'] == phase]
        if phase in TELEMETRY_PHASES:
            require(not ingress(phase, '[13]'), f'{phase}: UART3 capture was not asynchronous')
            raw = b''.join(blocks)
            marker = raw.index(b'@AIR ')
            field = raw.index(b'"temp_centi"', marker)
            boundaries = tuple(accumulate(map(len, blocks)))
            require(any(marker < end < marker + len(b'@AIR ') for end in boundaries)
                    and any(field < end < field + len(b'"temp_centi"') for end in boundaries),
                    f'{phase}: notification boundaries must split the prefix and a JSON field')
        # Low seven bits = simulated ATT payload length. With high bit set,
        # queue without draining. Zero means a real GAP disconnect/reconnect.
        stale = b'@AIR {"v":'
        encoded = bytes([0x80 + len(stale)]) + stale + b'\0'
        encoded += b''.join(bytes([len(block)]) + block for block in blocks)
        event_file = build / f'{phase}.notifications.bin'
        event_file.write_bytes(encoded)
        received = execute(exe, 'notifications', event_file)
        require(received == b''.join(blocks), f'{phase}: raw stream changed or stale bytes leaked after disconnect')
        records = [json.loads(line[5:]) for line in received.split(b'\n') if line.startswith(b'@AIR ')]
        if phase in expected:
            sequence, temp, rh, co2 = expected[phase]
            elapsed = case_reports[phase]['telemetry']['elapsed_ms']
            require(records == [dict(v=2, sequence=sequence, elapsed_ms=elapsed, temp_centi=temp, rh_centi=rh, co2_ppm=co2)],
                    f'{phase}: unexpected telemetry {records!r}')
        else:
            require(not records, f'{phase}: remote shell unexpectedly triggered telemetry: {records!r}')
        report[phase] = dict(ble_notifications=len(blocks), byte_count=len(received),
                             sha256=sha256(received).hexdigest(), records=records)
    result = dict(verdict='PASS', scope='Blue Pill real ELF plus ESP-IDF production DX32 central at simulated NimBLE/USART3 boundary; telemetry decoded by test oracle, not ESP firmware',
                  renode_summary_sha256=digest(evidence / 'summary.json'), source_elf_sha256=summary['elf_sha256'],
                  esp_build_sha256=digest(build / 'esp-build.json'), phases=report)
    (build / 'interop-summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(f'Cross-component bridge PASS: {build / "interop-summary.json"}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--esp-root', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--cc', default=os.environ.get('CC') or shutil.which('gcc') or 'cc')
    p = sub.add_parser('check')
    p.add_argument('--build', type=Path, required=True)
    p.add_argument('--renode-evidence', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == 'prepare':
            prepare(args.esp_root.resolve(), args.out.resolve(), args.cc)
        else:
            check(args.build.resolve(), args.renode_evidence.resolve())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'FAIL: {exc}\n')


if __name__ == '__main__':
    sys.exit(main())
