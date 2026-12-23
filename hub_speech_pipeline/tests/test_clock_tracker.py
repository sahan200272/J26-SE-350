"""The clock tracker must not stop a live session when adb drops."""

import unittest
from unittest import mock

from hub_speech_pipeline.watchdog.__main__ import ClockTracker, ClockUnavailable

TARGET = "hub_speech_pipeline.tools.verify_session.measure_clock"
GOOD = {"offset_ms": -100.0, "uncertainty_ms": 12.0, "best_rtt_ms": 24.0, "samples": 30}


class ClockTrackerTest(unittest.TestCase):
    def test_no_phone(self):
        self.assertIsNone(ClockTracker(None, 0, lambda m: None)())

    def test_unreachable_at_start_is_a_clear_error(self):
        with mock.patch(TARGET, side_effect=OSError(22, "Invalid argument")):
            with self.assertRaisesRegex(ClockUnavailable, "adb devices"):
                ClockTracker("X", 0, lambda m: None)

    def test_adb_lost_later_keeps_last_offset_and_recovers(self):
        newer = GOOD | {"offset_ms": -90.0}
        log = []
        with mock.patch(TARGET, side_effect=[GOOD, OSError(22, "Invalid argument"), ValueError("no samples"), newer]):
            clock = ClockTracker("X", -1, log.append)  # refresh on every call
            self.assertEqual(clock(), GOOD)
            self.assertEqual(clock(), GOOD)
            self.assertEqual(clock(), newer)
        self.assertEqual(len(clock.failures), 2)
        self.assertEqual(sum("WARNING" in m for m in log), 2)


if __name__ == "__main__":
    unittest.main()
