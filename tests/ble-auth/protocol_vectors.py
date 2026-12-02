#!/usr/bin/env python3
"""Build and exercise the production BLE codec against a Python stdlib peer."""

import argparse
import hashlib
import hmac
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
AUTH = (ROOT / "workspace/rt-thread-temp/bsp/stm32/stm32f103-blue-pill"
        / "applications/ble_auth")
HERE = Path(__file__).resolve().parent


def mac(key, msg):
    return hmac.digest(key, msg, hashlib.sha256)


def frame(kind, seq, payload, key):
    body = seq.to_bytes(8, "big") + payload
    header = bytes((0xB7, 1, kind)) + (len(body) + 16).to_bytes(2, "big")
    authenticated = header + body
    return authenticated + mac(key, authenticated)[:16]


def handshake_packet(kind, body):
    return bytes((0xB7, 1, kind)) + len(body).to_bytes(2, 'big') + body


def exchange(key, uid, nc, ns):
    transcript = b'BPM1\x01' + uid + nc + ns
    prk = mac(nc + ns, key)
    c2s, s2c = (mac(prk, transcript + label + b'\x01') for label in (b'c2s', b's2c'))
    return (handshake_packet(1, nc), handshake_packet(2, uid + ns + mac(key, b'server' + transcript)),
            handshake_packet(3, mac(key, b'client' + transcript)),
            handshake_packet(4, mac(s2c, b'finished' + transcript)), c2s, s2c)


def vectors():
    key = bytes(range(32))
    uid = bytes(range(0x10, 0x1C))
    nc = bytes(range(0x20, 0x30))
    ns = bytes(range(0x30, 0x40))
    transcript = b"BPM1\x01" + uid + nc + ns
    server = mac(key, b"server" + transcript)
    client = mac(key, b"client" + transcript)
    prk = mac(nc + ns, key)
    c2s = mac(prk, transcript + b"c2s\x01")
    s2c = mac(prk, transcript + b"s2c\x01")
    payload = bytes(range(64))
    # RFC 4231 test case 1; RFC 5869 appendix A.1 (first expand block).
    rfc_hmac = bytes.fromhex("b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7")
    rfc_prk = bytes.fromhex("077709362c2e32df0ddc3f0dc47bba6390b6c73bb50f9c3122ec844ad7c2b3e5")
    rfc_okm = bytes.fromhex("3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
                            "34007208d5b887185865")
    assert mac(b"\x0b" * 20, b"Hi There") == rfc_hmac
    assert mac(bytes(range(13)), b"\x0b" * 22) == rfc_prk
    first_block = mac(rfc_prk, bytes(range(0xF0, 0xFA)) + b"\x01")
    assert (first_block + mac(rfc_prk, first_block + bytes(range(0xF0, 0xFA)) + b"\x02"))[:42] == rfc_okm
    return {
        "key": key, "uid": uid, "nc": nc, "ns": ns,
        "challenge": uid + ns + server, "proof": client,
        "wrong_key_proof": mac(key[:-1] + bytes((key[-1] ^ 1,)), b"client" + transcript),
        "second_ns": bytes(range(0x40, 0x50)),
        "done": mac(s2c, b"finished" + transcript), "max_payload": payload,
        "incoming1": frame(0x10, 1, b"X", c2s),
        "incoming2": frame(0x10, 2, payload, c2s),
        "incoming0": frame(0x10, 0, b"X", c2s),
        "incoming_final": frame(0x10, (1 << 64) - 1, b"X", c2s),
        "incoming_wrong_dir_key": frame(0x10, 1, b"X", s2c),
        "outgoing1": frame(0x11, 1, payload, s2c),
        "outgoing2": frame(0x11, 2, b"Y", s2c),
        "outgoing_final": frame(0x11, (1 << 64) - 1, b"Y", s2c),
        "rfc_hmac": rfc_hmac, "rfc_prk": rfc_prk, "rfc_okm_first_block": rfc_okm[:32],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    parser.add_argument("--cflag", action="append", default=[])
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if not cc:
        parser.error(f"compiler not found: {args.cc}")
    vendor = AUTH / "vendor"
    sweet_b = vendor / "sweet-b"
    sources = [AUTH / "auth_protocol.c", HERE / "protocol_test.c",
               vendor / "source/utils.c", sweet_b / "src/sb_hmac_sha256.c",
               sweet_b / "src/sb_sha256.c"]
    with tempfile.TemporaryDirectory(prefix="bp-auth-") as temp:
        build = Path(temp)
        include = build / "vectors.h"
        include.write_text("\n".join(
            f"static const uint8_t v_{name}[] = {{ " + ", ".join(f"0x{byte:02x}" for byte in data) + " };"
            for name, data in vectors().items()
        ) + "\n", encoding="ascii")
        executable = build / ("protocol.exe" if os.name == "nt" else "protocol")
        print(f"Compiler: {cc}", flush=True)
        subprocess.run([cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
                        "-I", str(AUTH), "-I", str(vendor / "include"),
                        "-I", str(sweet_b / "include"), "-I", str(build),
                        *args.cflag, *map(str, sources), "-o", str(executable)], check=True)
        subprocess.run([str(executable)], check=True)


if __name__ == "__main__":
    main()
