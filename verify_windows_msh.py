#!/usr/bin/env python3
"""Smoke-test MSH over exactly one USB serial device with the given VID:PID."""
import argparse
import re
import sys
import time
from pathlib import Path

import serial
from serial.tools.list_ports import comports

PROMPT = re.compile(rb"(?:^|[\r\n])msh(?: [^\r\n>]*)?> ?")
HELP_HEADER = b"RT-Thread shell commands:"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vid_pid", help="Exact hardware ID, e.g. 1234:5678")
    parser.add_argument("--capture", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[\da-fA-F]{4}:[\da-fA-F]{4}", args.vid_pid):
        parser.error("vid_pid must be four hex digits, colon, four hex digits")
    vid, pid = [int(v, 16) for v in args.vid_pid.split(":")]
    ports = [p for p in comports() if (p.vid, p.pid) == (vid, pid)]
    if len(ports) != 1:
        sys.exit(f"Refusing to transmit: expected one {vid:04x}:{pid:04x} serial port, found {len(ports)}")
    port = ports[0]
    response = bytearray()
    try:
        with serial.Serial(port=port.device, baudrate=115200, bytesize=serial.EIGHTBITS,
                           parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
                           timeout=0.15, write_timeout=1, rtscts=False, dsrdtr=False) as link:
            link.reset_input_buffer()
            time.sleep(0.2)
            link.write(b"\rhelp\r")
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and len(response) < 8192:
                response.extend(link.read(min(512, 8192 - len(response))))
                header = response.find(HELP_HEADER)
                if header >= 0 and PROMPT.search(response, header + len(HELP_HEADER)):
                    break
    except serial.SerialException as error:
        sys.exit(f"Serial error on {port.device}: {error}")
    if args.capture:
        args.capture.write_bytes(response)
    print(f"{port.device} {vid:04x}:{pid:04x}")
    print(response.decode("utf-8", errors="replace"))
    header = response.find(HELP_HEADER)
    if header < 0 or not PROMPT.search(response, header + len(HELP_HEADER)):
        sys.exit("No complete MSH help response and returning prompt")
    print("PASS: full MSH command/reply over the Windows serial port")


if __name__ == "__main__":
    main()
