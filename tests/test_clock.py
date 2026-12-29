from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.clock import ClockCalibrationError, calibrate_clock
from ba_analyzer.parser.stream_parser import StreamRecord, iter_session_records
from ba_analyzer.pipeline import inspect_replay
from tests.helpers import write_replay


SAMPLE = Path("samples/fight_10348003.replay.zip")


def phase_record(time_ms: int, phase: int) -> StreamRecord:
    body = bytes([phase])
    return StreamRecord(0, time_ms, 0x00, 0x98, body, b"")


def other_record(time_ms: int) -> StreamRecord:
    return StreamRecord(0, time_ms, 0x02, 0x64, b"", b"")


class ClockTests(unittest.TestCase):
    def test_observed_phase_calibrates_stream_and_unix_time(self) -> None:
        calibration = calibrate_clock(
            [phase_record(0, 0x0A), other_record(20), phase_record(59999, 0x14), other_record(1880932)],
            fight_start_unix=1798507334,
            declared_duration_s=1820.872,
        )
        self.assertEqual(calibration.battle_start_stream_ms, 59999)
        self.assertAlmostEqual(calibration.battle_time_s(0), -59.999)
        self.assertAlmostEqual(calibration.stream_duration_s or 0, 1820.933)
        self.assertAlmostEqual(calibration.duration_delta_s or 0, 0.061)
        self.assertEqual(calibration.unix_to_battle_s(1798507446), 112)
        self.assertEqual(calibration.unix_to_stream_ms(1798507446), 171999)
        self.assertEqual(calibration.as_dict()["status"], "calibrated")

    def test_first_battle_marker_wins(self) -> None:
        calibration = calibrate_clock([phase_record(100, 0x14), phase_record(200, 0x14)])
        self.assertEqual(calibration.battle_start_stream_ms, 100)

    def test_missing_marker_is_explicit(self) -> None:
        with self.assertRaises(ClockCalibrationError):
            calibrate_clock([phase_record(0, 0x0A)])

    def test_empty_stream_has_uncalibrated_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            replay = write_replay(Path(temp) / "empty-stream.zip")
            result = inspect_replay(replay, include_stream=True)
        self.assertEqual(result.stream_summary["record_count"], 0)
        self.assertEqual(result.stream_summary["clock"]["status"], "uncalibrated")

    @unittest.skipUnless(SAMPLE.is_file(), "real replay sample is not available")
    def test_real_sample_clock(self) -> None:
        bundle = load_replay(SAMPLE)
        calibration = calibrate_clock(
            iter_session_records(bundle.read_stream()),
            fight_start_unix=1798507334,
            declared_duration_s=1820.872,
        )
        self.assertEqual(calibration.battle_start_stream_ms, 59999)
        self.assertEqual([change.phase for change in calibration.phase_changes], [0x0A, 0x14])
        self.assertAlmostEqual(calibration.duration_delta_s or 0, 0.061, places=3)


if __name__ == "__main__":
    unittest.main()
