"""Verify a heap budget and full replies through the live Windows MSH port."""
import argparse
import re
import time
from pathlib import Path

import serial
from serial.tools.list_ports import comports

PROMPT = re.compile(rb"(?:^|[\r\n])msh > *$")
FREE = re.compile(rb"(?m)^heap\s+(\d+)[ \t]+(\d+)[ \t]+(\d+)")
FAILURE = re.compile(rb"output truncated|unknown command|command not found|hard fault", re.I)
CASES = [(b"help", b"RT-Thread shell commands:"), (b"version", b"5.3.0"),
         (b"ps", b"tshell"), (b"list thread", b"stcdc"),
         (b"list timer", b"timer"), (b"list sem", b"shrx"),
         (b"list mutex", b"mutex"), (b"list memheap", b"pool size"),
         (b"list mempool", b"mempool"), (b"free", b"available size")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minimum", type=int, required=True)
    parser.add_argument("--capture", type=Path, required=True)
    args = parser.parse_args()
    ports = [p for p in comports() if (p.vid, p.pid) == (0x1209, 4)]
    if len(ports) != 1:
        raise SystemExit(f"Expected one STM32 USB CDC port, found {len(ports)}")
    replies, samples = [], []
    with serial.Serial(baudrate=115200, timeout=0.07, write_timeout=1) as link:
        link.port = ports[0].device
        link.dtr = link.rts = False
        link.open()
        link.reset_input_buffer()
        for _ in range(6):
            for command, expected in CASES:
                if link.write(command + b"\r") != len(command) + 1:
                    raise SystemExit(f"Short write for {command!r}")
                reply = bytearray()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    reply.extend(link.read(1024))
                    if expected in reply and PROMPT.search(reply):
                        break
                else:
                    raise SystemExit(f"Incomplete response for {command!r}: {bytes(reply)!r}")
                if FAILURE.search(reply):
                    raise SystemExit(f"Unexpected error for {command!r}: {bytes(reply)!r}")
                if command == b"free":
                    stats = FREE.search(reply)
                    if stats is None:
                        raise SystemExit(f"Malformed memory report: {bytes(reply)!r}")
                    samples.append(tuple(map(int, stats.groups())))
                replies.append(bytes(reply))
    args.capture.write_bytes(b"\n".join(replies))
    available = min(s[2] for s in samples)
    print(f"{ports[0].device}: {len(replies)} complete replies; heap samples (pool, peak, free): {samples}")
    if available < args.minimum:
        raise SystemExit(f"FAIL: {available} available bytes, target {args.minimum}")
    print(f"PASS: minimum {available} available bytes across the command regression")


if __name__ == "__main__":
    main()
