import argparse
import re
import time
from pathlib import Path

import serial
from serial.tools.list_ports import comports

PROMPT = re.compile(rb'(?:\A|[\r\n])msh > *\Z')
READING = re.compile(rb'^die_est=(-?\d+) C adc_raw=(\d+)\r?$', re.M)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('capture', type=Path)
    args = parser.parse_args()
    selected = [p for p in comports() if (p.vid, p.pid) == (0x1209, 0x0004)]
    if len(selected) != 1:
        raise SystemExit(f'Expected one verified Blue Pill USB CDC port (1209:0004), found {len(selected)}')
    port = selected[0].device
    with serial.Serial(baudrate=115200, timeout=0.12, write_timeout=1) as link, args.capture.open('xb') as capture:
        link.port = port
        link.dtr = link.rts = False
        link.open()

        def read_command(command):
            assert link.write(command + b'\r') == len(command) + 1
            reply = bytearray()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                reply.extend(link.read(1024))
                if PROMPT.search(reply):
                    break
            capture.write(b'\n>>> ' + command + b'\n' + reply + b'\n')
            capture.flush()
            assert PROMPT.search(reply), (port, command, bytes(reply))
            return bytes(reply)

        def read_idle():
            deadline = time.monotonic() + 1.6
            idle = bytearray()
            while time.monotonic() < deadline:
                idle.extend(link.read(256))
            capture.write(b'\n>>> 1.6 s idle\n' + (idle or b'<no bytes>') + b'\n')
            capture.flush()
            assert not idle, bytes(idle)

        link.reset_input_buffer()
        help_output = read_command(b'help')
        assert b'RT-Thread shell commands:' in help_output and re.search(rb'^temp\s+-', help_output, re.M), help_output
        for _ in range(2):
            reply = read_command(b'temp')
            values = READING.findall(reply)
            assert len(values) == 1, reply
            degrees, raw = (int(v) for v in values[0])
            assert 0 < raw < 4095 and -40 <= degrees <= 125, reply
            print(f'{port}: {degrees} C estimated die temperature; ADC raw {raw}', flush=True)
            read_idle()
        invalid = read_command(b'temp start')
        assert b'Usage: temp' in invalid and not READING.search(invalid), invalid
        assert b'5.3.0' in read_command(b'version')
        assert b'tshell' in read_command(b'ps')
    print(f'PASS {port}: two explicit one-line samples, both followed by idle silence; MSH remains responsive')


if __name__ == '__main__':
    main()
