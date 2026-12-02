"""Export verified Renode UART3 output as simulated BLE notifications.

This is transport input for the ESP receiver, not a substitute for a test
running its production code. Chunks contain the original bytes without parsing.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

STATUS_PHASE = 'remote-air-status'
TELEMETRY_PHASES = ('periodic-air-ready', 'periodic-air-bad-crc', 'periodic-air-recovery')
PHASES = ('remote-native-edit-partial', 'remote-native-edit-complete', STATUS_PHASE, *TELEMETRY_PHASES)
SPLITS = (1, 2, 5, 13, 3, 7, 20)


def chunks(data, cuts=()):
    offset = 0
    edges = iter(cuts)
    edge = next(edges, len(data))
    while offset < len(data):
        for size in SPLITS:
            block = data[offset:min(offset + size, edge)]
            if not block:
                return
            yield block
            offset += len(block)
            if offset == edge:
                edge = next(edges, len(data))


def export(evidence):
    report = json.loads((evidence / 'summary.json').read_bytes())
    if report.get('verdict') != 'PASS' or report.get('gate') != 'dx32-uart3':
        raise ValueError('Need a passing UART3 Renode run')
    cases = report.get('cases', [])
    if report.get('tests_passed') != len(cases) or not set(PHASES) <= {case['name'] for case in cases}:
        raise ValueError('Inconsistent Renode case count')
    for phase in PHASES:
        name = phase + '.ble.uart'
        raw = (evidence / name).read_bytes()
        if not raw or sha256(raw).hexdigest() != report['evidence_sha256'].get(name):
            raise ValueError(f'Missing, empty or modified captured bytes: {name}')
        cuts = ()
        if phase in TELEMETRY_PHASES:
            marker = raw.index(b'@AIR ')
            field = raw.index(b'"temp_centi"', marker)
            cuts = (marker + 2, field + 5)
        for index, block in enumerate(chunks(raw, cuts)):
            yield {'attribute': 'ffe2', 'phase': phase, 'index': index,
                   'hex': block.hex(), 'elf_sha256': report['elf_sha256']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('renode_evidence', type=Path)
    args = parser.parse_args()
    try:
        events = list(export(args.renode_evidence))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f'FAIL: {error}\n')
    for event in events:
        print(json.dumps(event, separators=(',', ':')))


if __name__ == '__main__':
    main()
