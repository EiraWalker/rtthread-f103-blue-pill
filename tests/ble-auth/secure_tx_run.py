#!/usr/bin/env python3
"""Run the production BLE transport and codec with scripted host RT/UART boundaries."""
# SPDX-License-Identifier: Apache-2.0
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from protocol_vectors import exchange, frame, handshake_packet

HERE = Path(__file__).resolve().parent
BOARD = HERE.parents[1] / 'workspace/rt-thread/bsp/stm32/stm32f103-blue-pill'
AUTH = BOARD / 'applications/ble_auth'
BOOT = 0x3031323334353637
CASES = ('aggregate', 'deadline-wrap', 'full-queue', 'fifo-backpressure', 'rx-priority',
         'flush-wait', 'revoke-before-start', 'revoke-during-flush', 'revoke-during-backpressure',
         'short-uart', 'rx-budget', 'usb-queued', 'usb-before-start', 'data-write-unlocked',
         'close-full-queue', 'close-shared-budget', 'close-drained', 'idle-tx', 'idle-rx', 'init-unwind')
DISABLED_CASE = 'idle-disabled'


def peer():
    key = bytes(range(32))  # synthetic fixture only
    uid = bytes(range(0x10, 0x1c))
    result = {'key': key}
    for session in (1, 2):
        nc = bytes(range(0x20 + session, 0x30 + session))
        ns = BOOT.to_bytes(8, 'big') + session.to_bytes(8, 'big')
        hello, challenge, proof, done, c2s, s2c = exchange(key, uid, nc, ns)
        result.update({
            f'hello{session}': hello, f'challenge{session}': challenge,
            f'proof{session}': proof, f'done{session}': done,
        })
        if session == 1:
            pattern = bytes(65 + i % 26 for i in range(256))
            for chunk in range(4):
                seq = chunk + 1
                result[f'pattern{seq}'] = frame(0x11, seq, pattern[64 * chunk:64 * seq], s2c)
            result.update({
                'aggregate': frame(0x11, 1, b'one\r\ntwo', s2c),
                'wrap_remainder': frame(0x11, 2, pattern[64:70] + b'!', s2c),
                'new_head_full': frame(0x11, 3, pattern[:64], s2c),
                'new_head_remainder': frame(0x11, 4, b'new', s2c),
                'fifo_fourth': frame(0x11, 4, pattern[192:255] + b'\r', s2c),
                'fifo_fifth': frame(0x11, 5, b'\nZ', s2c),
                'flush_output': frame(0x11, 1, b'pending', s2c),
                'close_output': frame(0x11, 1, pattern[:60] + b'OK\r\n', s2c),
                'c2s_command': frame(0x10, 1, b'K\r', c2s),
                'rx_burst': b''.join(frame(0x10, seq, bytes((byte,)) * 64, c2s)
                                     for seq, byte in enumerate(b'abcd', 1)),
                'short_prefix': result['pattern1'][:15],
                'blocked_hello': handshake_packet(1, bytes(range(0x50, 0x60))),
            })
        else:
            result['fresh_output'] = frame(0x11, 1, b'fresh', s2c)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default=os.environ.get('CC', 'gcc'))
    parser.add_argument('--cflag', action='append', default=[])
    parser.add_argument('--case', choices=(*CASES, DISABLED_CASE), action='append', default=[],
                        help='run only this case (repeatable)')
    parser.add_argument('--transport-source', type=Path, default=AUTH / 'secure_transport.c',
                        help='compile a frozen or deliberately mutated copy instead')
    parser.add_argument('--expect-source-sha256', help='require these exact transport source bytes')
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if not cc:
        parser.error(f'compiler not found: {args.cc}')
    transport = args.transport_source.read_bytes()
    if args.expect_source_sha256 and hashlib.sha256(transport).hexdigest() != args.expect_source_sha256:
        parser.error('transport source SHA-256 does not match --expect-source-sha256')

    vendor = AUTH / 'vendor'
    sweet = vendor / 'sweet-b'
    sources = [HERE / 'secure_tx_test.c', AUTH / 'auth_protocol.c',
               vendor / 'source/utils.c', sweet / 'src/sb_hmac_sha256.c', sweet / 'src/sb_sha256.c']
    includes = [HERE, AUTH, BOARD / 'board', BOARD / 'st_usb_cdc', vendor / 'include', sweet / 'include']
    with tempfile.TemporaryDirectory(prefix='bp-secure-tx-') as temp:
        build = Path(temp)
        env = dict(os.environ, TMP=temp, TEMP=temp, TMPDIR=temp)
        for name in ('rtthread', 'rthw', 'board'):
            (build / f'{name}.h').write_text('#include "secure_tx_fake.h"\n', encoding='ascii')
        # Freeze the selected source bytes so the compiler does not observe
        # a concurrent edit between reading the runner arguments and building.
        (build / 'secure_tx_source.h').write_bytes(transport)
        (build / 'secure_tx_vectors.h').write_text('\n'.join(
            f'static const uint8_t v_{name}[] = {{' + ', '.join(f'0x{byte:02x}' for byte in data) + '};'
            for name, data in peer().items()
        ) + '\n', encoding='ascii')
        selected = args.case or (*CASES, DISABLED_CASE)
        for group, flags in [(CASES, []), ((DISABLED_CASE,), ['-DBSP_DX32_SESSION_IDLE_MS=0'])]:
            cases = [case for case in selected if case in group]
            if not cases:
                continue
            executable = 'secure_tx_idle_disabled' if flags else 'secure_tx_test'
            exe = build / (executable + ('.exe' if os.name == 'nt' else ''))
            subprocess.run([
                cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Wshadow', '-Werror', '-pedantic',
                *[f'-I{path}' for path in [build, *includes]], *args.cflag, *flags,
                *map(str, sources), '-o', str(exe),
            ], check=True, env=env, timeout=30)
            for case in cases:
                subprocess.run([str(exe), case], check=True, timeout=5)


if __name__ == '__main__':
    main()
