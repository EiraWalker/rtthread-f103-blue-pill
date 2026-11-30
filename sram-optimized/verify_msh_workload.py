"""Exercise the Nano + MSH command set over the local STM32 USB CDC port."""
import argparse
import re
import time
from pathlib import Path

import serial
from serial.tools.list_ports import comports

COMMANDS = {b"free": b"6752", b"ps": b"tshell", b"list": b"list",
            b"version": b"5.3.0", b"help": b"RT-Thread shell commands:"}
PROMPT = re.compile(rb"(?:^|[\r\n])msh > *$")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    matches = [port for port in comports() if (port.vid, port.pid) == (0x1209, 0x0004)]
    if len(matches) != 1:
        raise SystemExit(f"Expected a single STM32 CDC device; got {len(matches)}")
    replies = []
    with serial.Serial(baudrate=115200, timeout=0.1, write_timeout=1) as link:
        link.port = matches[0].device
        link.dtr = link.rts = False
        link.open()
        link.reset_input_buffer()
        for _ in range(5):
            for command, expected in COMMANDS.items():
                reply = bytearray()
                link.write(command + b"\r")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    reply.extend(link.read(1024))
                    if expected in reply and PROMPT.search(reply):
                        break
                else:
                    raise SystemExit(f"MSH reply to {command!r} missing/incomplete: {bytes(reply)!r}")
                if re.search(rb"truncated|fault", reply, re.I):
                    raise SystemExit(f"Unexpected fault or truncated output: {bytes(reply)!r}")
                replies.append(bytes(reply))
    args.capture.write_bytes(b"\n".join(replies))
    print(b"\n".join(replies[:len(COMMANDS)]).decode(errors="replace"))
    print(f"PASS: {len(replies)} complete MSH replies over {matches[0].device} with DTR/RTS off")


if __name__ == "__main__":
    main()
