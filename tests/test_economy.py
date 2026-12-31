from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ba_analyzer.analytics.economy import analyze_economy
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.parser.semantic import (
    DamageRecord, EntityTimeline, SemanticFormatError, ShotRecord, StatusSample, parse_semantic_records,
)
from ba_analyzer.setup_local import prepare_local
from ba_analyzer.storage.repository import ANALYSIS_VERSION, ReplayRepository
from tests.helpers import replay_documents, write_replay
from tests.test_semantic import bytes_field, record, vint_field
from tests.test_v01_acceptance import replay_fixture


class EconomyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        docs = replay_documents()
        data = docs["replay_model"]["Details"]["FightStatistic"]["Data"]
        for pid, used, received, sent in [("1", 70, 30, 20), ("2", 30, 20, 30)]:
            data[pid].update(SupplyPointsConsumed=used, SupplyPointsConsumedFromAllies=received,
                             SupplyPointsConsumedByAllies=sent)
            next(iter(data[pid]["UnitData"].values()))["TotalSupplyPointsConsumed"] = used
        self.match = parse_match(load_replay(write_replay(self.root / "fixture.zip", docs)))
        self.clock = ClockCalibration(5000, (), 205000, 1000, 200)
        self.semantic = parse_semantic_records([])
        self.semantic.entities = {
            10: EntityTimeline(10, "Unit", 1, 501, 85000),
            11: EntityTimeline(11, "Unit", 2, 177, 105000),
        }
        self.catalog = StaticCatalog(self.root)
        self.catalog.units = {501: {"role": "MLRS"}, 177: {"role": "MANPADS"}}

    def report(self, window_s=20):
        return analyze_economy(self.match, self.semantic, self.clock, self.catalog, window_s=window_s)

    def test_decode_score_marker_and_reject_truncated_payload(self):
        body = vint_field(1, 13) + bytes_field(2, bytes(16))
        result = parse_semantic_records([record(105000, 0, 81, body)])
        self.assertEqual(result.score_updates, [(105000, "00" * 16)])
        self.assertEqual(result.objectives, [])
        malformed = vint_field(1, 13) + bytes_field(2, bytes(15))
        result = parse_semantic_records([record(1, 0, 81, malformed)])
        self.assertEqual(result.issue_count, 1)
        self.assertFalse(result.score_updates)
        with self.assertRaisesRegex(SemanticFormatError, "offset"):
            parse_semantic_records([record(1, 0, 81, malformed)], strict=True)

    def test_clock_boundaries_duplicates_and_first_contact(self):
        self.semantic.score_updates = [(205000, "end"), (105000, "mid"), (105000, "mid")]
        self.semantic.shots = [ShotRecord(ms, 10, 1, None, None) for ms in (105000, 84000)]
        tempo = self.report()["all"]["tempo"]
        self.assertEqual(tempo["points_by_bin"], [0, 290, 0, 0])
        first, second = tempo["periods"]
        self.assertEqual((first["points"], first["window_points"], first["previous_points"]), (200, 200, 0))
        self.assertEqual(first["active_points"], 0)
        self.assertEqual(first["window_units"][0]["contact_s"], 100)
        self.assertEqual(second["points"], 90)
        self.semantic.damages = [DamageRecord(104999, 10, 1, 5, 4)]
        self.assertEqual(self.report()["all"]["tempo"]["periods"][0]["active_points"], 200)

    def test_no_invented_periods_and_incomplete_windows(self):
        self.semantic.entities[11].born_stream_ms = 205000
        self.semantic.entities[10].entity_kind = "GhostRoot"
        tempo = self.report(120)["all"]["tempo"]
        self.assertEqual(tempo["excluded_points"], 200)
        self.assertEqual(tempo["points_by_bin"][-1], 90)
        self.assertEqual(len(tempo["periods"]), 1)
        self.assertFalse(tempo["periods"][0]["has_marker"])
        self.assertIsNone(tempo["periods"][0]["previous_points"])
        self.semantic.score_updates = [(195000, "one")]
        tail = self.report()["all"]["tempo"]["periods"][1]
        self.assertEqual((tail["window_s"], tail["window_points"]), (10, 90))
        self.semantic.score_updates = [(i * 10000, "many") for i in range(1, 5)]
        self.assertEqual(len(self.report()["all"]["tempo"]["periods"]), 1)
        with self.assertRaises(ValueError):
            self.report(0)

    def test_supply_totals_are_separate_from_recovery_and_shots(self):
        self.semantic.entities[10].health = [StatusSample(96000, 8), StatusSample(86000, 4)]
        self.semantic.shots = [ShotRecord(105000, 10, 1, None, None)]
        result = self.report()
        supply = result["all"]["supply"]
        self.assertEqual(supply["groups_kg"], {"artillery": 70, "air_defense": 30, "other": 0, "unknown": 0})
        self.assertEqual(supply["known_kg"], 100)
        self.assertEqual(supply["difference_kg"], 0)
        self.assertEqual(supply["consumers"][0]["hp_gained"], 4)
        self.assertEqual(supply["consumers"][0]["shots"], 1)
        self.assertEqual(supply["ally_share"], .5)
        self.assertEqual(result["players"]["1"]["supply"]["ally_share"], 30 / 70)
        self.assertEqual(result["players"]["2"]["supply"]["by_allies_kg"], 30)

    def test_missing_inputs_zero_denominator_and_missing_roles(self):
        self.catalog.units.clear()
        self.match = replace(self.match, players=(replace(self.match.players[0], supply_used=0),
                                                   self.match.players[1]))
        result = self.report()
        self.assertIsNone(result["players"]["1"]["supply"]["ally_share"])
        self.assertEqual(result["all"]["supply"]["groups_kg"]["unknown"], 100)
        self.assertEqual(result["all"]["supply"]["difference_kg"], -70)
        docs = replay_documents()
        docs["replay_model"]["Details"]["FightStatistic"]["Data"]["1"]["SupplyPointsConsumed"] = "Inf"
        self.match = parse_match(load_replay(write_replay(self.root / "missing.zip", docs)))
        missing = self.report()["all"]["supply"]
        self.assertEqual(missing["missing_units"], 2)
        self.assertIsNone(missing["reported_kg"])
        self.assertIsNone(missing["from_allies_kg"])
        json.dumps(missing, allow_nan=False)

    def test_prepare_backfills_v2_once(self):
        replay = replay_fixture(self.root / "old.replay.zip", fight_id=42)
        db = self.root / "test.db"
        with patch("ba_analyzer.setup_local.cache_scene", return_value=[]), \
             patch.object(StaticCatalog, "load", return_value=None):
            self.assertEqual(prepare_local(db, self.root, [replay]), 0)
            with ReplayRepository(db) as repo:
                with repo.connection:
                    repo.connection.execute("UPDATE analysis_runs SET analysis_version=2, diagnostics_json='{}'")
            self.assertEqual(prepare_local(db, self.root, []), 0)
            with ReplayRepository(db) as repo:
                run = repo.get_analysis_run(42)
                self.assertEqual(run["analysis_version"], ANALYSIS_VERSION)
                self.assertIn("economy", run["diagnostics"])
                self.assertIn("scoot", run["diagnostics"])
            with patch("ba_analyzer.setup_local.import_replay") as importer:
                self.assertEqual(prepare_local(db, self.root, []), 0)
                importer.assert_not_called()
