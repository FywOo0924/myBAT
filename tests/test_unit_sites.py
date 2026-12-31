from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from ba_analyzer.analytics.roi import analyze_roi
from ba_analyzer.analytics.unit_sites import analyze_sites, unit_hotspots
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.parser.semantic import (
    EntityTimeline, MissileLaunch, ObjectiveRecord, PositionSample, SemanticFormatError, ShotRecord, parse_semantic_records,
)
from ba_analyzer.storage.repository import ANALYSIS_VERSION, ReplayRepository, SCHEMA_VERSION
from tests.helpers import write_replay
from tests.test_semantic import bytes_field, record, signed, varint, vint_field


class UnitSitesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        match = parse_match(load_replay(write_replay(self.root / "site.zip")))
        self.match = replace(match, units=tuple(replace(u, death_time_unix=None) for u in match.units))
        self.clock = ClockCalibration(1000, (), 201000, 1000, 200)
        self.catalog = StaticCatalog(self.root)
        self.catalog.units = {
            501: {"type": "Infantry", "role": "Recon Infantry"},
            177: {"type": "Vehicle", "role": "Long-range SAM"},
            99: {"role": "ATGM Infantry", "weapons": [{"a": "TOW", "g": True, "r": [1000, 0, 0]}]},
        }
        self.catalog.ammo = {5: {"kind": "missile", "name": "TOW"}, 7: {"kind": "missile", "name": "PAC"},
                             9: {"kind": "indirect", "name": "HE"}, 1: {"kind": "bullet", "name": "MG"}}
        self.semantic = parse_semantic_records([])
        self.semantic.entities = {
            10: EntityTimeline(10, "Unit", 1, 501, 1000),
            11: EntityTimeline(11, "Unit", 2, 177, 1000),
        }
        self.semantic.entities[10].positions = [
            PositionSample(1000, 10, 0, 55), PositionSample(61000, 40, 0, 55)]
        self.semantic.entities[11].positions = [
            PositionSample(3000, 260, 0, 22), PositionSample(1500, 12, 0, 22)]

    def report(self):
        roi = analyze_roi(self.match, self.semantic, self.catalog)
        return analyze_sites(self.match, self.semantic, self.clock, self.catalog, roi)

    def test_missile_envelope_malformed_and_unsupported(self):
        def spawn(payload):
            body = (varint(0) + varint(7) + b"Missile" + signed(80) + signed(1)
                    + varint(len(payload)) + payload + bytes(12))
            return record(8000, 0xD2, 0, body)

        descriptor = vint_field(1, 101) + bytes_field(3, bytes_field(1, vint_field(3, 5))) + vint_field(4, 10)
        result = parse_semantic_records([spawn(descriptor)])
        self.assertEqual(result.launches, [MissileLaunch(8000, 80, 10, 1, 5)])
        self.assertEqual(result.shots, [])
        result = parse_semantic_records([spawn(vint_field(1, 100))])
        self.assertEqual(result.skipped_messages["unsupported_missile_descriptor"], 1)
        with self.assertRaisesRegex(SemanticFormatError, "offset"):
            parse_semantic_records([spawn(descriptor[:-1])], strict=True)
        self.assertEqual(parse_semantic_records([spawn(descriptor[:-1])]).issue_count, 1)

    def test_recon_hold_has_observed_end_and_is_interrupted_by_local_space(self):
        report = self.report()
        self.assertEqual(len(report["sites"]), 1)
        self.assertEqual(report["sites"][0]["hold_s"], 60)
        self.assertEqual(report["sites"][0]["map_z"], -55)
        for parent, x in [(11, 10), (None, float("inf")), (None, None), (None, 41)]:
            track = self.semantic.entities[10].positions
            track.insert(1, PositionSample(31000, x, 0, 55, parent))
            self.assertFalse(self.report()["sites"])
            track.pop(1)
        self.semantic.entities[10].positions.pop()
        self.assertFalse(self.report()["sites"])

    def test_shots_and_launch_conflicts_exclude_silent_units(self):
        self.semantic.shots = [ShotRecord(3000, 10, 1, None, None)]
        self.assertFalse(self.report()["sites"])
        self.semantic.shots.clear()
        self.semantic.launches = [MissileLaunch(2000, 80, 10, 2, 5)]
        report = self.report()
        self.assertFalse(report["sites"])
        self.assertEqual(report["diagnostics"]["unverified_source"], 1)
        self.semantic.launches = [MissileLaunch(2000, 80, 10, 1, 5)]
        self.assertEqual(self.report()["sites"][0]["kind"], "atgm")

    def test_representative_cell_deduplicates_salvos_and_rejects_future_points(self):
        self.semantic.launches = [MissileLaunch(ms, n, 11, 2, 7)
                                  for ms, n in [(3500, 82), (2000, 81), (1100, 80), (3500, 82)]]
        report = self.report()
        grid = unit_hotspots([report], "sam", 1)
        self.assertEqual(report["diagnostics"]["duplicate_launch"], 1)
        self.assertEqual(report["diagnostics"]["unlocated_or_outside_life"], 1)
        self.assertEqual(grid["site_count"], 1)
        self.assertEqual(grid["cells"][0]["center_x"], 125)
        self.assertEqual(grid["cells"][0]["evidence"][0]["event_id"], 81)
        self.semantic.launches.append(MissileLaunch(3700, 83, 11, 2, 7))
        grid = unit_hotspots([self.report()], "sam")
        self.assertEqual(grid["cells"][0]["center_x"], 375)
        self.assertEqual(grid["cells"][0]["evidence"][0]["event_count"], 2)
        self.assertFalse(unit_hotspots([report], "sam", 0)["cells"])

    def test_artillery_uses_indirect_evidence_before_death(self):
        self.catalog.units[177]["role"] = "MLRS"
        self.semantic.shots = [ShotRecord(ms, 11, ammo, None, None)
                               for ms, ammo in [(2000, 1), (3000, 9), (3100, 9)]]
        self.semantic.entities[11].end_stream_ms = 3100
        cell = unit_hotspots([self.report()], "artillery")["cells"][0]
        self.assertEqual(cell["evidence"][0]["total_events"], 1)
        self.assertEqual(cell["evidence"][0]["battle_s"], 2)
        self.catalog.units.clear()
        self.assertTrue(self.report()["diagnostics"]["catalog_unavailable"])

    def test_filter_before_cell_choice_and_resolve_control_at_event_time(self):
        self.semantic.score_updates = [(4000, "b"), (3000, "a"), (3000, "c"), (201000, "d")]
        self.semantic.objectives = [
            ObjectiveRecord(4000, 9, 1, 2, True),
            ObjectiveRecord(2000, 5, 0, 1, True),
            ObjectiveRecord(2000, 5, 0, 1, True),
            ObjectiveRecord(3000, 5, 1, 2, False),
        ]
        self.semantic.launches = [MissileLaunch(ms, i, 11, 2, 7)
                                  for i, ms in enumerate([1900, 2000, 2100, 3000, 4000, 201000])]
        report = self.report()
        self.assertEqual(unit_hotspots([report], "sam")["cells"][0]["center_x"], 125)
        for phase, control, first, count, score in [
                (1, "unknown", 1900, 1, None), (1, "trailing", 2000, 2, (1, 0)),
                (2, "even", 3000, 1, (0, 0)), (3, "leading", 4000, 2, (0, 1))]:
            grid = unit_hotspots([report], "sam", 1, phase=phase, control=control)
            self.assertEqual(grid["site_count"], 1)
            cell = grid["cells"][0]
            self.assertEqual(cell["center_x"], 125 if phase == 1 else 375)
            item, = cell["evidence"]
            self.assertNotIn("observations", item)
            self.assertEqual((item["stream_ms"], item["total_events"], item["objectives"]),
                             (first, count, score))
        self.assertEqual(unit_hotspots([report], "sam", phase=1, control="leading")["matched_match_count"], 0)

    def test_unknown_markers_and_rating_range(self):
        for markers in [[], [(ms, "x") for ms in (2000, 3000, 4000, 5000)]]:
            self.semantic.score_updates = markers
            report = self.report()
            self.assertEqual(unit_hotspots([report], "recon", phase=0, elo_min=1000)["site_count"], 1)
            self.assertFalse(unit_hotspots([report], "recon", elo_max=1000)["cells"])
            self.assertFalse(unit_hotspots([report], "recon", elo_unknown=True)["cells"])
        for is_bot, elo in [(True, 1000), (False, None), (False, float("nan"))]:
            self.match = replace(self.match, players=tuple(replace(p, is_bot=is_bot, elo_before=elo)
                                                          for p in self.match.players))
            report = self.report()
            self.assertEqual(unit_hotspots([report], "recon", elo_unknown=True)["site_count"], 1)
            self.assertFalse(unit_hotspots([report], "recon", elo_min=0)["cells"])
            self.assertFalse(unit_hotspots([report], "recon", elo_max=1500)["cells"])

    def test_recon_selects_longest_qualifying_anchor_after_filter(self):
        self.semantic.score_updates = [(70000, "x")]
        self.semantic.entities[10].positions.extend([
            PositionSample(71000, 301, 0, 55), PositionSample(171000, 301, 0, 55)])
        report = self.report()
        self.assertEqual(unit_hotspots([report], "recon")["cells"][0]["center_x"], 375)
        site = unit_hotspots([report], "recon", phase=1)["cells"][0]["evidence"][0]
        self.assertEqual((site["x"], site["hold_s"]), (10, 60))

    def test_supply_uses_first_world_observation_and_needs_no_static_catalog(self):
        self.catalog.units.clear()
        self.semantic.score_updates = [(3000, "a")]
        self.semantic.objectives = [ObjectiveRecord(1800, 1, None, 2, True),
                                    ObjectiveRecord(2000, 1, 0, 1, True)]
        self.semantic.entities[22] = EntityTimeline(
            22, "Supply", 1, None, 1000, 4000, b"\x14" + bytes(4),
            positions=[PositionSample(3200, 450, 0, 45), PositionSample(800, 99, 0, 45),
                       PositionSample(1200, 10, 0, 45, 11), PositionSample(2000, 80, 0, 45)])
        self.semantic.entities[23] = EntityTimeline(23, "Supply", 2, None, 1200)
        report = self.report()
        self.assertEqual(report["diagnostics"]["unlocated_supply"], 1)
        grid = unit_hotspots([report], "supply", 0, phase=1, control="leading")
        cell, = grid["cells"]
        self.assertEqual((cell["center_x"], cell["explosion_count"]), (125, 1))
        self.assertNotIn("kill_value", cell)
        self.assertEqual(cell["evidence"][0]["battle_s"], 1)
        self.assertFalse(unit_hotspots([report], "supply", phase=2)["cells"])

    def test_v7_migration_and_cross_match_isolation(self):
        path = self.root / "old.db"
        schema = Path("ba_analyzer/storage/schema.sql").read_text()
        old = schema[:schema.index("CREATE TABLE IF NOT EXISTS unit_site_reports")] + schema[schema.index("CREATE TABLE IF NOT EXISTS opening_summaries"):]
        with sqlite3.connect(path) as db:
            db.executescript(old)
            db.execute("PRAGMA user_version = 7")
            db.execute("""INSERT INTO matches
                (fight_id,replay_sha256,format_version,client_version,game_version,map_id,map_name,
                 map_scene,lobby_type,status,duration_s,replay_path)
                VALUES (42,'old',1,'1.5.0-test','test',7,'TestMap','TestScene','Custom','End',200,'a.zip')""")
        with ReplayRepository(path) as repo:
            self.assertEqual(repo.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(repo.unit_site_reports(42), ([], 1))
            for f, change in [(43, {}), (44, {}), (45, {"client_version": "old"}), (46, {"map_scene": "elsewhere"})]:
                repo.import_match(replace(self.match, fight_id=f, **change), str(f))
                report = self.report()
                report["sites"][0]["fight_id"] = f
                if f == 44:
                    report["sites"][0]["elo_before"] = 1500
                with repo.connection:
                    repo.connection.execute("INSERT INTO analysis_runs VALUES (?,?,0,0,0,0,'{}','now')", (f, ANALYSIS_VERSION))
                    repo.connection.execute("INSERT INTO unit_site_reports VALUES (?,?)", (f, json.dumps(report)))
        with ReplayRepository(path) as repo:
            reports, missing = repo.unit_site_reports(42)
            self.assertEqual(missing, 1)
            grid = unit_hotspots(reports, "recon")
            self.assertEqual(grid["cells"][0]["match_count"], 2)
            self.assertEqual(grid["cells"][0]["site_count"], 2)
            filtered = unit_hotspots(reports, "recon", elo_min=1500)
            self.assertEqual((filtered["match_count"], filtered["matched_match_count"]), (2, 1))
            self.assertEqual(filtered["cells"][0]["evidence"][0]["fight_id"], 44)
            with repo.connection:
                repo.connection.execute("UPDATE unit_site_reports SET report_json=? WHERE fight_id=43",
                                        (json.dumps({"sites": [], "diagnostics": {}}),))
            self.assertEqual(repo.unit_site_reports(42)[1], 2)
            repo.import_match(replace(self.match, fight_id=43), "replacement")
            self.assertEqual(len(repo.unit_site_reports(42)[0]), 1)
            self.assertFalse(repo.connection.execute("PRAGMA foreign_key_check").fetchall())
