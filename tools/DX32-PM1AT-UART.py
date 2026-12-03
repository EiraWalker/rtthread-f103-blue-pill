"""Send AT commands to an explicitly selected DX32 UART (requires pyserial).

Only response sizes are printed: a module can echo a command containing a secret.
"""
import argparse
import math
import sys


MAX_RESPONSE_BYTES = 4096


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True, help='Serial port to open')
    parser.add_argument('--baud', type=int, default=115200, help='Baud rate (default: 115200)')
    parser.add_argument('--timeout', type=float, default=0.5,
                        help='Read/write timeout in seconds (default: 0.5)')
    args = parser.parse_args(argv)
    if not args.port.strip():
        parser.error('--port must not be empty')
    if args.baud <= 0:
        parser.error('--baud must be positive')
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('--timeout must be positive and finite')

    try:
        import serial
    except ImportError:
        parser.error('pyserial is required; install it with python -m pip install pyserial')

    try:
        with serial.Serial(args.port, args.baud, timeout=args.timeout,
                           write_timeout=args.timeout) as port:
            print('Serial port open. Press Ctrl+C to exit.')
            while True:
                command = input('AT> ')
                if not command:
                    continue
                try:
                    data = command.encode('ascii') + bytes((13, 10))  # CRLF
                except UnicodeEncodeError:
                    print('AT commands must contain only ASCII characters.', file=sys.stderr)
                    continue
                if port.write(data) != len(data):
                    print('Serial write was incomplete.', file=sys.stderr)
                    return 1
                # Do not flush/drain the port: the write and this read both have timeouts.
                response = port.read(MAX_RESPONSE_BYTES)
                print(f'RX: {len(response)} bytes')
    except (EOFError, KeyboardInterrupt):
        return 0
    except (OSError, OverflowError, ValueError):
        print('Serial I/O failed; check the selected port, baud rate and timeout.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
