"""Interactive Windows BLE terminal for Blue Pill BPM1 v1 (Python 3.10+, bleak).

Install: python -m pip install bleak
Run:     python bluepill_ble_shell.py --address <BLE address>
Or save the address, alone on one line, in bluepill_ble_shell.address
next to the script. Do not put a PSK in that file.
Exit:    Ctrl+] (local); Ctrl+C is forwarded to MSH.
The PSK is entered interactively and is never saved by this client.
BPM1 authenticates traffic but does not encrypt it.
"""
import argparse
import asyncio
import codecs
import ctypes
import getpass
import hashlib
import hmac
import math
import os
import re
import secrets
import struct
import sys
from contextlib import contextmanager
from pathlib import Path

from bleak import BleakClient, BleakScanner

RX = '0000ffe1-0000-1000-8000-00805f9b34fb'
TX = '0000ffe2-0000-1000-8000-00805f9b34fb'
SERVICE = '0000ffe0-0000-1000-8000-00805f9b34fb'
ADDRESS_FILE = Path(__file__).with_suffix('.address')
DEFAULT_SCAN_TIMEOUT = 60.0
MAX_TELEMETRY_BYTES = 1024  # Includes the terminating LF.


def mac(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def header(kind, n):
    return struct.pack('>BBBH', 0xB7, 1, kind, n)


class Records:
    def __init__(self, telemetry=False):
        self.buf = bytearray()
        self.queue = asyncio.Queue()
        self.telemetry = telemetry
        self.failed = False

    def notify(self, _sender, data):
        if self.failed:
            return
        self.buf.extend(data)
        try:
            while self.buf:
                if self.buf[0] == 0xB7:
                    if len(self.buf) < 5:
                        return
                    if self.buf[1] != 1:
                        raise ValueError('Unexpected BPM1 version')
                    n = int.from_bytes(self.buf[3:5], 'big')
                    if n > 88:
                        raise ValueError('Invalid BPM1 packet length')
                    if len(self.buf) < 5 + n:
                        return
                    p = bytes(self.buf[:5+n])
                    del self.buf[:5+n]
                    self.queue.put_nowait(p)
                elif self.buf[0] == ord('@'):
                    end = self.buf.find(b'\n')
                    if end < 0:
                        if len(self.buf) > MAX_TELEMETRY_BYTES:
                            raise ValueError('Overlong telemetry record')
                        return
                    if end + 1 > MAX_TELEMETRY_BYTES:
                        raise ValueError('Overlong telemetry record')
                    if not self.buf.startswith(b'@AIR '):
                        raise ValueError('Invalid telemetry record')
                    p = bytes(self.buf[:end+1])
                    del self.buf[:end+1]
                    if self.telemetry:
                        # Telemetry is unauthenticated; never emit raw control characters.
                        print('\n[telemetry, unverified]', ascii(p.decode('ascii', errors='replace').rstrip()), flush=True)
                else:
                    raise ValueError(f'Unexpected record prefix: {self.buf[0]:02x}')
        except Exception as exc:
            self.buf.clear()
            self.failed = True
            self.queue.put_nowait(exc)

    async def get(self, timeout=None):
        p = await asyncio.wait_for(self.queue.get(), timeout) if timeout is not None else await self.queue.get()
        if isinstance(p, Exception):
            raise p
        return p


def verify(p, kind, n):
    if p[:5] != header(kind, n) or len(p) != 5+n:
        raise ValueError(f'Unexpected handshake packet: {p[:5].hex()}')
    return p[5:]


class Session:
    def __init__(self, client, rx, records):
        self.client, self.rx, self.records = client, rx, records
        self.response = 'write' in rx.properties
        if not self.response and 'write-without-response' not in rx.properties:
            raise RuntimeError('FFE1 is not writable')
        self.c2s = self.s2c = None
        self.seq_in = self.seq_out = 1
        self.last_tx = None

    async def send(self, p):
        # Preserve the chunk size and pacing of the real-board smoke test.
        for i in range(0, len(p), 20):
            await asyncio.wait_for(self.client.write_gatt_char(self.rx, p[i:i+20], response=self.response), 5)
            if not self.response:
                await asyncio.sleep(0.02)

    async def authenticate(self, key, expected_uid):
        nc = secrets.token_bytes(16)
        await self.send(header(1,16) + nc)
        body = verify(await self.records.get(3), 2, 60)
        uid, ns, rs = body[:12], body[12:28], body[28:]
        transcript = b'BPM1\x01' + uid + nc + ns
        if expected_uid and uid.hex() != expected_uid.lower():
            raise RuntimeError('Board UID does not match expected UID')
        if not hmac.compare_digest(rs, mac(key, b'server' + transcript)):
            raise RuntimeError('Server HMAC mismatch: wrong PSK or unexpected peer')
        print('CHALLENGE verified; board UID:', uid.hex())
        prk = mac(nc+ns, key)
        self.c2s = mac(prk, transcript+b'c2s\x01')
        self.s2c = mac(prk, transcript+b's2c\x01')
        await self.send(header(3,32) + mac(key, b'client'+transcript))
        finish = verify(await self.records.get(3), 4, 32)
        if not hmac.compare_digest(finish, mac(self.s2c, b'finished'+transcript)):
            raise RuntimeError('DONE HMAC mismatch')
        self.last_tx = asyncio.get_running_loop().time()
        print('Authentication OK')

    def decode(self, p):
        if not 30 <= len(p) <= 93 or p[:5] != header(0x11,len(p)-5):
            raise RuntimeError('Invalid server DATA packet')
        if not hmac.compare_digest(p[-16:], mac(self.s2c, p[:-16])[:16]):
            raise RuntimeError('Server DATA HMAC mismatch')
        if int.from_bytes(p[5:13], 'big') != self.seq_in:
            raise RuntimeError('Unexpected server sequence')
        self.seq_in += 1
        return p[13:-16]

    async def write(self, payload):
        # Single writer; sequence numbers continue across all commands.
        for offset in range(0, len(payload), 64):
            chunk = payload[offset:offset+64]
            p = header(0x10, 8+len(chunk)+16) + self.seq_out.to_bytes(8,'big') + chunk
            await self.send(p+mac(self.c2s,p)[:16])
            self.seq_out += 1
            self.last_tx = asyncio.get_running_loop().time()


SPECIAL = {'H': b'\x1b[A', 'P': b'\x1b[B', 'M': b'\x1b[C', 'K': b'\x1b[D',
           'G': b'\x1b[H', 'O': b'\x1b[F', 'S': b'\x1b[3~',
           '\x8d': b'\x1b[A', '\x91': b'\x1b[B'}


@contextmanager
def console_mode():
    """Disable local Ctrl+C processing and enable ANSI output where supported."""
    if os.name != 'nt' or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError('Interactive mode requires a Windows console (PowerShell, CMD or Windows Terminal)')
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.GetStdHandle.argtypes = [wintypes.DWORD]
    k.GetStdHandle.restype = wintypes.HANDLE
    k.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.GetConsoleMode.restype = wintypes.BOOL
    k.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.SetConsoleMode.restype = wintypes.BOOL
    ih, oh = k.GetStdHandle(-10 & 0xffffffff), k.GetStdHandle(-11 & 0xffffffff)
    im, om = wintypes.DWORD(), wintypes.DWORD()
    if not k.GetConsoleMode(ih, ctypes.byref(im)) or not k.GetConsoleMode(oh, ctypes.byref(om)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k.SetConsoleMode(ih, im.value & ~0x0007):  # processed, line, echo input
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        k.SetConsoleMode(oh, om.value | 0x0005)  # processed output + VT processing
        yield
    finally:
        k.SetConsoleMode(ih, im.value)
        k.SetConsoleMode(oh, om.value)


async def keyboard(session):
    import msvcrt
    extended = False
    while True:
        if asyncio.get_running_loop().time() - session.last_tx >= 300:
            raise TimeoutError('Five-minute BPM1 idle limit reached; reconnect to authenticate again')
        data = bytearray()
        while len(data) < 48 and msvcrt.kbhit():
            ch = msvcrt.getwch()
            if extended:
                data.extend(SPECIAL.get(ch, b''))
                extended = False
            elif ch in ('\x00', '\xe0'):
                extended = True
            elif ch == '\x1d':  # Ctrl+]
                return 'local exit'
            elif ch == '\n':
                data.extend(b'\r')
            elif ord(ch) < 128:
                data.extend(ch.encode('ascii'))
            # FinSH terminal input is ASCII; ignore non-ASCII key events.
        if data:
            await session.write(data)
        else:
            await asyncio.sleep(0.01)


async def receive(session, first_prompt):
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
    rolling = b''
    while True:
        payload = session.decode(await session.records.get())
        sys.stdout.write(decoder.decode(payload))
        sys.stdout.flush()
        if not first_prompt.is_set():
            rolling = (rolling + payload)[-64:]
            if b'msh >' in rolling or b'msh>' in rolling:
                first_prompt.set()


def target_address(address):
    if address is None:
        try:
            address = ADDRESS_FILE.read_text(encoding='utf-8-sig').strip()
        except FileNotFoundError:
            raise ValueError(f'Specify --address or set the BLE address in {ADDRESS_FILE.name}') from None
        except (OSError, UnicodeError) as exc:
            raise ValueError(f'Cannot read {ADDRESS_FILE.name}') from exc
    if not re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}', address):
        raise ValueError('BLE address must have the form XX:XX:XX:XX:XX:XX')
    return address.upper()


def print_discovered_device(device):
    # The peripheral controls its name. Keep it on one terminal-safe line.
    label = ascii(device.name)[1:-1] if device.name else 'BLE device'
    address = ascii(device.address)[1:-1]
    print(f'Found {label} ({address})')


async def scan_for_address(target, timeout=DEFAULT_SCAN_TIMEOUT):
    if not target or not target.strip():
        raise ValueError('An explicit BLE address is required')
    expected = target.casefold()
    label = ascii(target)[1:-1]
    # Keep the scanner listening across delayed advertisements after disconnect.
    # Windows may omit the name, and FFE0 is shared by unrelated radios.
    print(f'Scanning for BLE device ({label}) for up to {timeout:g} seconds...', flush=True)
    device = await BleakScanner.find_device_by_filter(
        lambda d, _adv: d.address.casefold() == expected, timeout=timeout)
    if device is None:
        raise RuntimeError(f'{label} not found after {timeout:g} seconds of scanning; '
                           'check advertising, disconnect other BLE clients, or specify --address for another board')
    return device


async def discover(address=None, timeout=DEFAULT_SCAN_TIMEOUT):
    return await scan_for_address(target_address(address), timeout)


async def run(args, key):
    dev = await discover(args.address, args.scan_timeout)
    print_discovered_device(dev)
    records = Records(args.telemetry)
    disconnected = asyncio.Event()
    async with BleakClient(dev, timeout=20.0, disconnected_callback=lambda _: disconnected.set()) as client:
        service = client.services.get_service(SERVICE)
        if service is None:
            raise RuntimeError('FFE0 service missing')
        rx, tx = service.get_characteristic(RX), service.get_characteristic(TX)
        if rx is None or tx is None:
            raise RuntimeError('FFE1/FFE2 characteristics missing')
        session = Session(client, rx, records)
        await client.start_notify(tx, records.notify)
        await session.authenticate(key, args.uid)
        print('Ctrl+] exits locally. Ctrl+C is sent to MSH. No encryption.')
        first_prompt = asyncio.Event()
        tasks = [asyncio.create_task(receive(session, first_prompt)),
                 asyncio.create_task(disconnected.wait()),
                 asyncio.create_task(first_prompt.wait())]
        try:
            # Wait for the actual remote prompt before accepting keystrokes.
            done, _ = await asyncio.wait(tasks, timeout=8, return_when=asyncio.FIRST_COMPLETED)
            if tasks[0] in done:
                tasks[0].result()
            if tasks[1] in done:
                raise ConnectionError('BLE disconnected before MSH prompt')
            if tasks[2] not in done:
                raise TimeoutError('Timed out waiting for MSH prompt')
            with console_mode():
                kb = asyncio.create_task(keyboard(session))
                tasks.append(kb)
                done, _ = await asyncio.wait([tasks[0], tasks[1], kb], return_when=asyncio.FIRST_COMPLETED)
                if tasks[0] in done:
                    tasks[0].result()
                if tasks[1] in done:
                    raise ConnectionError('BLE disconnected')
                if kb in done:
                    kb.result()
            print('\n[local exit]')
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if client.is_connected:
                try:
                    await client.stop_notify(tx)
                except Exception:
                    pass  # context manager still disconnects


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address', help=f'BLE address (default: read {ADDRESS_FILE.name})')
    parser.add_argument('--scan-timeout', type=float, default=DEFAULT_SCAN_TIMEOUT,
                        help=f'maximum discovery time in seconds (default: {DEFAULT_SCAN_TIMEOUT:g})')
    parser.add_argument('--uid', help='Expected 24-hex-character STM32 UID')
    parser.add_argument('--telemetry', action='store_true', help='Display unauthenticated @AIR records; may interrupt terminal display')
    args = parser.parse_args()
    if not math.isfinite(args.scan_timeout) or args.scan_timeout <= 0:
        parser.error('--scan-timeout must be positive and finite')
    try:
        args.address = target_address(args.address)
    except ValueError as exc:
        parser.error(str(exc))
    if os.name != 'nt' or not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error('Run this interactive client in a Windows console')
    if args.uid and (len(args.uid) != 24 or any(c not in '0123456789abcdefABCDEF' for c in args.uid)):
        parser.error('--uid must be 24 hex digits')
    try:
        secret = getpass.getpass('PSK (64 hex digits): ')
        if len(secret) != 64 or any(c not in '0123456789abcdefABCDEF' for c in secret):
            parser.error('PSK must contain exactly 64 hex digits')
        key = bytes.fromhex(secret)
        del secret
        asyncio.run(run(args, key))
    except KeyboardInterrupt:
        print('\nInterrupted.')
        raise SystemExit(130)
    except Exception as exc:
        print(f'\nFAILED: {type(exc).__name__}: {exc}', file=sys.stderr)
        print('Reconnect BLE and rerun; check local USB input, PSK and PB4 if needed.', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
