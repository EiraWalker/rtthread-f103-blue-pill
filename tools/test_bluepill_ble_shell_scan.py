import contextlib
import io
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bluepill_ble_shell as shell


class ConnectedToCandidate(Exception):
    """Stop at the connection boundary without a radio or credentials."""


def advertisement(address, *, name=None, cached_name=None, services=()):
    return (SimpleNamespace(address=address, name=cached_name),
            SimpleNamespace(local_name=name, service_uuids=list(services)))


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    target = '02:00:00:00:00:10'

    async def test_late_advertisement_is_found_with_one_scan(self):
        device, adv = advertisement(self.target)
        calls = []

        async def scan(match, timeout):
            calls.append(timeout)
            # Live trace: the first target event arrived after about 41.5 s.
            if sum(calls) > 41.5 and match(device, adv):
                return device
            return None

        with patch.object(shell.BleakScanner, 'find_device_by_filter', scan), \
                contextlib.redirect_stdout(io.StringIO()):
            selected = await shell.discover(self.target)
        self.assertEqual(selected, device)
        self.assertEqual(calls, [60.0])

    async def start_client(self, events, address=None, scan_timeout=60.0):
        calls = []
        chosen = []
        error = None

        async def scan(match, timeout):
            calls.append(timeout)
            return next((device for when, (device, adv) in events
                         if when < timeout and match(device, adv)), None)

        def connect(device, **_kwargs):
            chosen.append(device)
            raise ConnectedToCandidate

        output = io.StringIO()
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / 'bluepill_ble_shell.address'
            config.write_text(self.target + '\n', encoding='utf-8-sig')
            with patch.object(shell, 'ADDRESS_FILE', config), \
                    patch.object(shell.BleakScanner, 'find_device_by_filter', scan), \
                    patch.object(shell, 'BleakClient', connect), contextlib.redirect_stdout(output):
                try:
                    await shell.run(SimpleNamespace(address=address, telemetry=False,
                                                    scan_timeout=scan_timeout), b'')
                except ConnectedToCandidate:
                    pass
                except RuntimeError as exc:
                    error = str(exc)
        return chosen, calls, output.getvalue(), error

    async def test_unnamed_ffe0_device_is_discovered(self):
        other = advertisement('11:00:00:00:00:01')
        unnamed_other = advertisement('11:00:00:00:00:02', services=(shell.SERVICE,))
        named_other = advertisement('11:00:00:00:00:03', name='DX32-PM1AT', services=(shell.SERVICE,))
        target = advertisement(self.target, services=(shell.SERVICE.upper(),))
        selected, waits, output, error = await self.start_client(
            list(enumerate((other, unnamed_other, named_other, target))))
        self.assertEqual(selected, [target[0]])
        self.assertEqual(waits, [60.0])
        self.assertIn(f'Found BLE device ({self.target})', output)
        self.assertIsNone(error)

    async def test_named_dx32_still_works_without_a_service_list(self):
        target = advertisement(self.target, name='DX32-PM1AT', cached_name='DX32-PM1AT')
        selected, waits, _, error = await self.start_client([(1, target)])
        self.assertEqual(selected, [target[0]])
        self.assertEqual(waits, [60.0])
        self.assertIsNone(error)

    async def test_explicit_address_does_not_fall_back_to_another_radio(self):
        other = advertisement(self.target, name='DX32-PM1AT', services=(shell.SERVICE,))
        address = '11:00:00:00:00:ab'
        target = advertisement(address.upper())
        selected, waits, _, error = await self.start_client([(1, other), (2, target)], address=address)
        self.assertEqual(selected, [target[0]])
        self.assertEqual(waits, [60.0])
        self.assertIsNone(error)

    async def test_custom_scan_budget_can_find_later_advertisement(self):
        target = advertisement(self.target)
        selected, waits, _, error = await self.start_client([(65, target)], scan_timeout=75)
        self.assertEqual(selected, [target[0]])
        self.assertEqual(waits, [75.0])
        self.assertIsNone(error)

    async def test_no_match_is_bounded_and_never_connects(self):
        other = advertisement('11:00:00:00:00:01', name='DX32-PM1AT', services=(shell.SERVICE,))
        selected, waits, _, error = await self.start_client([(1, other), (50, other)])
        self.assertEqual(selected, [])
        self.assertEqual(waits, [60.0])
        self.assertIsNotNone(error)
        self.assertIn('not found after 60 seconds', error or '')

    def test_bad_cli_timeout_or_address_fails_without_psk(self):
        for arg, error in (('--scan-timeout=0', 'positive and finite'),
                           ('--scan-timeout=-1', 'positive and finite'),
                           ('--scan-timeout=nan', 'positive and finite'),
                           ('--scan-timeout=inf', 'positive and finite'),
                           ('--scan-timeout=bad', 'invalid float'),
                           ('--address=not-a-mac', 'XX:XX:XX:XX:XX:XX')):
            with self.subTest(arg=arg):
                result = subprocess.run([sys.executable, '-B', str(Path(shell.__file__)), arg],
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 2)
                self.assertIn(error, result.stderr)
                self.assertNotIn('PSK (64 hex digits)', result.stderr)

    async def test_missing_config_requires_address(self):
        with TemporaryDirectory() as tmp, \
                patch.object(shell, 'ADDRESS_FILE', Path(tmp) / 'bluepill_ble_shell.address'):
            with self.assertRaisesRegex(ValueError, 'Specify --address'):
                await shell.discover()


if __name__ == '__main__':
    unittest.main()
