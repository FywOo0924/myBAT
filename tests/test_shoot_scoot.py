from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from ba_analyzer.analytics.shoot_scoot import ScootConfig, analyze_scoot
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.parser.semantic import (
    EntityTimeline, MissileLaunch, PositionSample, ShotRecord, parse_semantic_records,
)
from tests.helpers import write_replay


class ScootTests(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as directory:
            self.match = parse_match(load_replay(write_replay(Path(directory) / "guns.zip")))
        self.clock = ClockCalibration(5000, (), 205000, 1000, 200)
        self.catalog = StaticCatalog()
        self.catalog.units = {501: {"name": "Rocket", "role": "MLRS"},
                              177: {"name": "Gun", "role": "Self-Propelled Artillery"}}
        self.catalog.ammo = {5: {"kind": "indirect", "name": "HE"}, 7: {"kind": "bullet", "name": "MG"}}
        self.data = parse_semantic_records([])
        self.gun = EntityTimeline(10, "Unit", 1, 501, 5000)
        self.data.entities[10] = self.gun
        self.gun.positions = [PositionSample(6000, 10, 0, 20), PositionSample(24000, 10, 0, 20)]
        self.data.shots = [ShotRecord(8000, 10, 5, None, None)]

    def run_report(self, config=ScootConfig()):
        result = analyze_scoot(self.match, self.data, self.clock, self.catalog, config)
        json.dumps(result, allow_nan=False)
        return result

    def test_end_of_salvo_and_exit_on_deadline(self):
        self.data.shots += [ShotRecord(7000, 10, 5, None, None), ShotRecord(8500, 10, 7, None, None)]
        self.gun.positions += [PositionSample(23000, 10, 0, 50)]
        report = self.run_report()
        row, = report["salvos"]
        self.assertEqual((row["start_s"], row["last_s"], row["exit_s"]), (2, 3, 15))
        self.assertEqual(row["origin"], (10, -20))
        self.assertEqual(row["exit_point"], (10, -50))
        self.assertEqual(row["event_ids"], ["shot:000001", "shot:000000"])
        self.assertEqual(report["all"]["score"], 100)
        self.assertIsNone(report["players"]["2"]["score"])
        self.assertTrue(row["enemy_artillery_kill"])
        self.assertFalse(row["stationary_counter"])

    def test_hold_and_counter_require_fresh_stationary_evidence_and_enemy(self):
        report = self.run_report()
        row, = report["salvos"]
        self.assertEqual((row["held_s"], row["death_s"], row["killer_net_id"]), (16, 20, 11))
        self.assertEqual(report["all"]["stationary_counter_rate"], 1)
        self.assertEqual(report["players"]["1"]["score"], 0)
        self.assertFalse(self.run_report(ScootConfig(death_position_max_age_ms=999))["salvos"][0]["stationary_counter"])
        self.catalog.units[177]["role"] = "Fighter"
        self.assertFalse(self.run_report()["salvos"][0]["enemy_artillery_kill"])
        self.catalog.units[177]["role"] = "MLRS"
        self.match = replace(self.match, players=tuple(replace(p, team_id=0) for p in self.match.players))
        self.assertFalse(self.run_report()["salvos"][0]["enemy_artillery_kill"])

    def test_incomplete_gap_local_late_or_missing_positions(self):
        self.gun.positions[-1] = PositionSample(24000, 41, 0, 20)
        self.assertIsNone(self.run_report()["all"]["score"])
        self.gun.positions.append(PositionSample(23000, 11, 0, 21))
        row, = self.run_report()["salvos"]
        self.assertEqual((row["grade"], row["exit_s"]), ("late", 16))
        self.assertFalse(row["stationary_counter"])
        self.gun.positions.append(PositionSample(9500, 0, 0, 0, 99))
        self.assertTrue(self.run_report()["salvos"][0]["track_interrupted"])
        self.assertIsNone(self.run_report()["all"]["score"])
        self.gun.positions = [PositionSample(7000, float("nan"), 0, 10)]
        self.assertIsNone(self.run_report()["salvos"][0]["origin"])
        self.assertEqual(self.run_report()["diagnostics"]["missing_origin"], 1)

    def test_launch_dedup_gap_boundary_and_final_loss_only(self):
        self.data.launches = [MissileLaunch(20000, 70, 10, 1, 5)] * 2 + [MissileLaunch(21000, 71, 10, 2, 5)]
        self.data.shots += [ShotRecord(ms, 10, 5, None, None) for ms in (4999, 25000)]
        report = self.run_report()
        self.assertEqual(report["all"]["rounds"], 2)
        self.assertEqual(report["all"]["salvos"], 1)
        self.assertEqual(report["diagnostics"]["duplicate_launch"], 1)
        self.assertEqual(report["diagnostics"]["unverified_launch"], 1)
        self.assertEqual(report["diagnostics"]["outside_life"], 2)
        result = self.run_report(ScootConfig(salvo_gap_ms=11999))
        self.assertEqual([r["outcome"] for r in result["salvos"]], ["next_salvo", "killed"])
        self.assertEqual(result["all"]["enemy_artillery_kills"], 1)
        self.assertEqual(result["all"]["unknown"], 2)

    def test_removal_and_bad_config(self):
        self.match = replace(self.match, units=tuple(replace(u, was_refunded=True) for u in self.match.units))
        self.gun.end_stream_ms = 15000
        row, = self.run_report()["salvos"]
        self.assertEqual(row["outcome"], "refund")
        self.assertIsNone(row["death_s"])
        self.assertEqual(row["grade"], "unknown")
        for limit in [0, -1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                ScootConfig(exit_m=limit)
