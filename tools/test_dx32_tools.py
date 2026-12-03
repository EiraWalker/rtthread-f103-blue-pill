"""Offline CLI regressions for the DX32 host tools. No radio or serial port is used."""
import contextlib
import hashlib
import hmac
import io
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bleak
import bluepill_ble_shell as shell
import bluepill_ble_test as smoke


TOOLS = Path(__file__).resolve().parent
UART = TOOLS / 'DX32-PM1AT-UART.py'
SMOKE = TOOLS / 'bluepill_ble_test.py'


def cli(script, *args):
    # No site packages, device libraries, or inherited Python module paths.
    return subprocess.run([sys.executable, '-I', '-S', '-B', str(script), *args],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)


class UARTTests(unittest.TestCase):
    def test_import_and_help_do_not_require_serial(self):
        result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c',
                                 'import runpy, sys; runpy.run_path(sys.argv[1])', str(UART)],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        result = cli(UART, '--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--port', result.stdout)

    def test_port_is_required_and_timeout_must_be_positive_and_finite(self):
        for args, message in [((), '--port'), (('--port=',), '--port')] + [
            (('--port=fixture', f'--timeout={value}'), 'positive and finite')
            for value in ('0', '-1', 'nan', 'inf')
        ]:
            with self.subTest(args=args):
                result = cli(UART, *args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)

    def test_explicit_port_uses_bounded_io_and_never_logs_payload(self):
        command = 'AT+FIXTURE-SECRET'
        wire = command.encode('ascii') + b'\r\n'
        response = b'\x1b[2J' + wire + b'private-response'
        calls = []

        @contextlib.contextmanager
        def open_serial(port, baudrate, *, timeout, write_timeout):
            calls.append((port, baudrate, timeout, write_timeout))

            def write(data):
                calls.append(data)
                return len(data)

            def read(size):
                self.assertEqual(size, 4096)
                calls.append(size)
                return response

            try:
                yield SimpleNamespace(read=read, write=write)
            finally:
                calls.append('closed')

        def next_command(_prompt):
            if len(calls) == 1:
                return command
            raise EOFError

        output = io.StringIO()
        with patch.dict(sys.modules, {'serial': SimpleNamespace(Serial=open_serial)}), \
                patch('builtins.input', next_command), contextlib.redirect_stdout(output):
            main = runpy.run_path(str(UART))['main']
            self.assertEqual(main(['--port', 'fixture']), 0)
        self.assertEqual(calls, [('fixture', 115200, 0.5, 0.5), wire, 4096, 'closed'])
        self.assertIn(f'RX: {len(response)} bytes', output.getvalue())
        for leaked in (command, wire.hex(' ').upper(), 'private-response', '\x1b', 'TX:'):
            self.assertNotIn(leaked, output.getvalue())


class BLETests(unittest.IsolatedAsyncioTestCase):
    address = '02:00:00:00:00:10'

    async def test_terminal_stays_open_without_keyboard_input_past_five_minutes(self):
        clock = SimpleNamespace(now=0.0)
        keys, writes = [], []

        async def sleep(_seconds):
            self.assertFalse(keys)
            clock.now = 301.0
            keys.append('\x03')  # Ctrl+C stops a remote foreground command.

        async def write(data):
            writes.append(bytes(data))
            keys.append('\x1d')  # Ctrl+] is still the local exit.

        keyboard = SimpleNamespace(kbhit=lambda: bool(keys), getwch=lambda: keys.pop(0))
        event_loop = SimpleNamespace(time=lambda: clock.now)
        client_asyncio = SimpleNamespace(get_running_loop=lambda: event_loop, sleep=sleep)
        with patch.object(shell, 'asyncio', client_asyncio), patch.dict(sys.modules, msvcrt=keyboard):
            self.assertEqual(await shell.keyboard(SimpleNamespace(last_tx=0.0, write=write)), 'local exit')
        self.assertEqual(writes, [b'\x03'])

    def test_smoke_help_and_missing_address_need_no_transport_or_key(self):
        result = cli(SMOKE, '--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--address', result.stdout)
        for args in ((), ('--address=',)):
            with self.subTest(args=args):
                result = cli(SMOKE, *args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('--address', result.stderr)
                self.assertNotIn('PSK (64 hex digits)', result.stdout + result.stderr)

    async def test_active_client_escapes_advertised_device_name(self):
        device = SimpleNamespace(name='DX32\x1b[2J\x9b\n\u202e', address=self.address)
        output = io.StringIO()
        with patch.object(shell, 'discover', return_value=device), \
                patch.object(shell, 'BleakClient', side_effect=ConnectionError('offline fixture')), \
                contextlib.redirect_stdout(output), self.assertRaises(ConnectionError):
            await shell.run(SimpleNamespace(address=self.address, scan_timeout=60, telemetry=False), b'')
        self.assertIn(r'DX32\x1b[2J\x9b\n\u202e', output.getvalue())
        self.assertEqual(len(output.getvalue().splitlines()), 1)

    async def run_smoke(self, telemetry, *, minimum_scan_time=0.0):
        key, uid, nonce = b'K' * 32, b'U' * 12, b'N' * 16
        target = SimpleNamespace(name='DX32\x1b[2J', address=self.address)
        other = SimpleNamespace(name='DX32', address='02:00:00:00:00:20')
        characteristic = SimpleNamespace(properties=['write'])
        service = SimpleNamespace(get_characteristic=lambda _: characteristic)
        wire = bytearray()
        output = io.StringIO()

        def mac(k, data):
            return hmac.digest(k, data, hashlib.sha256)

        def record(kind, data):
            return bytes((0xB7, 1, kind)) + len(data).to_bytes(2, 'big') + data

        async def scan(filter_fn, timeout):
            self.assertFalse(filter_fn(other, SimpleNamespace(local_name='DX32')))
            self.assertTrue(filter_fn(target, SimpleNamespace(local_name=None)))
            self.assertGreater(timeout, minimum_scan_time)
            return target

        class FakeClient:
            services = SimpleNamespace(get_service=lambda _: service)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exception):
                pass

            async def start_notify(self, _characteristic, notify):
                self.notify = notify
                for part in telemetry:
                    self.notify(None, part)

            async def stop_notify(self, _characteristic):
                pass

            async def write_gatt_char(self, _characteristic, data, *, response):
                wire.extend(data)
                if len(wire) < 5 or len(wire) != 5 + int.from_bytes(wire[3:5], 'big'):
                    return
                kind, body = wire[2], bytes(wire[5:])
                wire.clear()
                if kind == 1:
                    self.transcript = b'BPM1\x01' + uid + body + nonce
                    prk = mac(body + nonce, key)
                    self.c2s = mac(prk, self.transcript + b'c2s\x01')
                    self.s2c = mac(prk, self.transcript + b's2c\x01')
                    challenge = uid + nonce + mac(key, b'server' + self.transcript)
                    self.notify(None, record(2, challenge))
                elif kind == 3:
                    if not hmac.compare_digest(body, mac(key, b'client' + self.transcript)):
                        raise AssertionError('Incorrect smoke-test authentication proof')
                    self.notify(None, record(4, mac(self.s2c, b'finished' + self.transcript)))
                    self.send_prompt(1, b'\x1b[1mmsh >')
                elif kind == 0x10:
                    expected = record(kind, body)
                    if (body[8:-16] != b'version' + bytes((13,))
                            or body[-16:] != mac(self.c2s, expected[:-16])[:16]):
                        raise AssertionError('Incorrect smoke-test command or authentication tag')
                    self.send_prompt(2, b'fixture version\nmsh >')

            def send_prompt(self, seq, prompt):
                p = record(0x11, seq.to_bytes(8, 'big') + prompt + bytes(16))[:-16]
                self.notify(None, p + mac(self.s2c, p)[:16])

        def connect(device, **_kwargs):
            self.assertIs(device, target)
            return FakeClient()

        with patch.object(shell.BleakScanner, 'find_device_by_filter', scan), \
                patch.object(bleak, 'BleakClient', connect), contextlib.redirect_stdout(output):
            try:
                await smoke.run(SimpleNamespace(address=self.address, uid=uid.hex(), command='version'), key)
            except ValueError as exc:
                return output.getvalue(), str(exc)
        return output.getvalue(), None

    async def test_legacy_reuses_continuous_address_only_scan(self):
        output, error = await self.run_smoke([], minimum_scan_time=41.5)
        self.assertIsNone(error)
        self.assertIn('MSH smoke test completed', output)

    async def test_legacy_telemetry_is_escaped_and_authenticated_shell_is_unchanged(self):
        output, error = await self.run_smoke([b'@AIR fixture\x1b', b'[2J\x9b\x00\n'])
        self.assertIsNone(error)
        self.assertIn('Authentication OK', output)
        self.assertIn('board UID: ' + (b'U' * 12).hex(), output)
        self.assertIn(r'@AIR fixture\x1b[2J', output)
        self.assertIn(r'DX32\x1b[2J', output)
        self.assertIn('\x1b[1mmsh >', output)  # Only authenticated MSH output stays raw.
        self.assertNotIn('\x1b[2J', output)
        self.assertNotIn('\x00', output)
        self.assertNotIn((b'K' * 32).hex(), output)
        self.assertIn('fixture version', output)

    async def test_legacy_rejects_complete_and_fragmented_overlong_telemetry(self):
        valid_prefix = b'@AIR ' + b'x' * 1018
        # Count the newline against the 1024-byte cap without rejecting a valid boundary record.
        output, error = await self.run_smoke([valid_prefix, b'\n'])
        self.assertIsNone(error)
        self.assertIn('[telemetry', output)
        for parts in ([valid_prefix + b'x\n'], [valid_prefix + b'x', b'\n'], [valid_prefix + b'xx']):
            with self.subTest(part_lengths=[len(p) for p in parts]):
                output, error = await self.run_smoke(parts)
                self.assertIn('telemetry record', error or '')
                self.assertNotIn('[telemetry', output)


if __name__ == '__main__':
    unittest.main()
