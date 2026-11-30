import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blue_pill_flash_capacity import (HALF, PAGE, TOP_PAGE, CapacityError,
                                      run_capacity_test)


class FakeBoard:
    def __init__(self):
        self.lower = b'firmware' + b'\xff' * (HALF - 8)
        self.upper = b'\xff' * HALF
        self.writes = []
        self.erases = 0
        self.resets = 0
        self.fail_write = None
        self.alias_probe = False

    def snapshot(self, label, *, halt=False):
        return self.lower, self.upper

    def program(self, label, image, address, erase_marker):
        self.writes.append(address)
        data = image.read_bytes()
        start = HALF - PAGE if address == TOP_PAGE else 0
        self.upper = self.upper[:start] + data
        if self.alias_probe and address == TOP_PAGE:
            self.lower = self.lower[:start] + data
        if label == self.fail_write:
            raise CapacityError('simulated link failure after write')

    def erase_upper(self):
        self.upper = b'\xff' * HALF
        self.erases += 1

    def reset(self):
        self.resets += 1


class CapacityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.board = FakeBoard()
        self.reference = self.board.lower

    def test_two_patterns_and_exact_restore(self):
        result = run_capacity_test(self.board, self.work, self.reference)
        self.assertEqual(result['verified_flash_bytes'], 131072)
        self.assertEqual(self.board.writes, [TOP_PAGE, 0x08010000, 0x08010000])
        self.assertEqual(self.board.lower, self.reference)
        self.assertEqual(self.board.upper, b'\xff' * HALF)
        self.assertEqual((self.board.erases, self.board.resets), (1, 1))
        self.assertTrue((self.work / 'before.bin').is_file())

    def test_nonblank_upper_refused_before_any_mutation(self):
        self.board.upper = b'\x00' + self.board.upper[1:]
        with self.assertRaisesRegex(CapacityError, 'not blank'):
            run_capacity_test(self.board, self.work, self.reference)
        self.assertEqual((self.board.writes, self.board.erases, self.board.resets), ([], 0, 0))

    def test_unknown_installed_firmware_refused_before_any_mutation(self):
        with self.assertRaisesRegex(CapacityError, 'reference firmware'):
            run_capacity_test(self.board, self.work, b'\xff' * HALF)
        self.assertEqual((self.board.writes, self.board.erases, self.board.resets), ([], 0, 0))

    def test_failed_write_restores_without_reporting_success(self):
        self.board.fail_write = 'pattern-a'
        with self.assertRaisesRegex(CapacityError, 'simulated link failure'):
            run_capacity_test(self.board, self.work, self.reference)
        self.assertEqual(self.board.upper, b'\xff' * HALF)
        self.assertEqual((self.board.erases, self.board.resets), (1, 1))

    def test_probe_alias_never_triggers_another_erase(self):
        self.board.alias_probe = True
        with self.assertRaisesRegex(CapacityError, 'no automatic erase'):
            run_capacity_test(self.board, self.work, self.reference)
        self.assertEqual((self.board.writes, self.board.erases, self.board.resets), ([TOP_PAGE], 0, 0))


if __name__ == '__main__':
    unittest.main()
