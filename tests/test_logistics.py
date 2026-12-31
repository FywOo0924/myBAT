from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from ba_analyzer.analytics.logistics import supply_audit, supply_outcome
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.storage.repository import ReplayRepository
from tests.helpers import write_replay


SITE = dict(net_id=20, owner_player_id=1, x=10, map_z=-50, born_stream_ms=500,
            battle_s=10, end_stream_ms=11000, removal_reason_hex="14ff000000",
            stock_kg=0, stock_stream_ms=10200)
DEATH = dict(death_idx=0, victim_net_id=5, victim_player_id=2, killer_net_id=9,
             victim_cost=55, battle_s=12, x=110, z=50)
PLAYERS = [dict(player_id=i, team_id=team) for i, team in [(1, 0), (2, 0), (3, 1)]]


class LogisticsTests(unittest.TestCase):
    def test_removal_requires_valid_payload_and_timing(self):
        for reason in ("14", "14aa0f0z00", None, "140000000000", "aa00000000"):
            self.assertEqual(supply_outcome(dict(SITE, removal_reason_hex=reason)), "unknown")
        self.assertEqual(supply_outcome(dict(SITE, end_stream_ms=499)), "unknown")
        self.assertEqual(supply_outcome(dict(SITE, end_stream_ms=None)), "unknown")
        self.assertEqual(supply_outcome(dict(SITE, end_stream_ms=None, removal_reason_hex=None)), "open")
        self.assertEqual(supply_outcome(dict(SITE, removal_reason_hex="0A00000000")), "other")
        self.assertIsNone(supply_audit([], [], [])["known_stock_kg"])

    def test_bax_sign_inclusive_limits_and_overlapping_review_windows(self):
        deaths = [DEATH, dict(DEATH, victim_player_id=3), dict(DEATH, victim_player_id=99),
                  dict(DEATH, battle_s=7.99), dict(DEATH, x=110.01), dict(DEATH, x=None)]
        result = supply_audit([dict(SITE, net_id=21), SITE], deaths, PLAYERS)
        self.assertEqual(result["nearby_victim_count"], 1)
        self.assertEqual(result["nearby_known_cost_points"], 55)
        self.assertEqual(result["known_stock_kg"], 0)
        self.assertEqual([e["net_id"] for e in result["events"]], [20, 21])
        for event in result["events"]:
            self.assertEqual(len(event["nearby_deaths"]), 1)
            self.assertEqual(event["nearby_deaths"][0]["distance_m"], 100)
            self.assertEqual(event["nearby_deaths"][0]["delta_s"], 2)
        with self.assertRaises(ValueError):
            supply_audit([], [], [], radius_m=float("nan"))

    def test_unavailable_team_clock_position_and_inventory(self):
        for change in ({"owner_player_id": 8}, {"battle_s": None}, {"map_z": None}):
            result = supply_audit([dict(SITE, **change, stock_stream_ms=11000)], [DEATH], PLAYERS)
            self.assertFalse(result["events"][0]["can_compare"])
            self.assertEqual(result["nearby_victim_count"], 0)
            self.assertIsNone(result["known_stock_kg"])
        for value in (-1, None, float("inf")):
            self.assertIsNone(supply_audit([dict(SITE, stock_kg=value)], [], [])["known_stock_kg"])

    def test_nonfinite_coordinates_do_not_break_json_or_count_as_nearby(self):
        bad = [dict(DEATH, x=float("nan")), dict(DEATH, z=float("-inf")),
               dict(DEATH, battle_s=float("nan"))]
        events = supply_audit([SITE, dict(SITE, net_id=21, x=float("inf"))], bad, PLAYERS)["events"]
        json.dumps(events, allow_nan=False)
        self.assertEqual(events[0]["nearby_deaths"], [])
        self.assertEqual(events[0]["unlocated_death_count"], 2)
        self.assertIsNone(events[1]["x"])
        self.assertFalse(events[1]["can_compare"])

    def test_hp_window_signed_offsets_missing_amount_and_inclusive_edges(self):
        with tempfile.TemporaryDirectory() as tmp, ReplayRepository(Path(tmp) / "test.db") as repo:
            repo.import_match(parse_match(load_replay(write_replay(Path(tmp) / "sample.zip"))), "sample")
            repo.connection.executemany(
                """INSERT INTO damage_events
                   (fight_id, event_idx, victim_net_id, stream_time_ms, amount, previous_health, current_health)
                   VALUES (42, ?, ?, ?, ?, 10, 9)""",
                [(0, 10, 4001, 1), (1, 10, 4000, 1), (2, 11, 2000, 1), (3, 10, 0, float("inf"))],
            )
            self.assertEqual(repo.damage_in_window(42, 10, 2000, 2000), [
                {"event_idx": 3, "amount": None, "delta_ms": -2000},
                {"event_idx": 1, "amount": 1, "delta_ms": 2000},
            ])

    def test_repository_filters_scene_version_and_selects_pre_removal_stock(self):
        with tempfile.TemporaryDirectory() as tmp, ReplayRepository(Path(tmp) / "test.db") as repo:
            match = parse_match(load_replay(write_replay(Path(tmp) / "sample.zip")))
            for fid, change in enumerate([{}, {}, {"map_scene": "Other"}, {"client_version": "older"},
                                          {"map_id": 8}], 1):
                repo.import_match(replace(match, fight_id=fid, **change), str(fid))
                db = repo.connection
                db.execute("UPDATE matches SET battle_start_stream_ms=1350 WHERE fight_id=?", (fid,))
                db.execute("""INSERT INTO semantic_entities
                           (fight_id, net_id, entity_kind, owner_player_id, born_stream_ms,
                            end_stream_ms, removal_reason_hex)
                           VALUES (?, 77, 'Supply', 1, 1000, 2000, '14ff000000')""", (fid,))
                db.executemany("""INSERT INTO semantic_positions
                               (fight_id,net_id,sample_idx,stream_time_ms,x,z,parent_net_id)
                               VALUES (?,77,?,?,10,50,?)""",
                               [(fid, 0, 1500, None), (fid, 1, 1800, 0 if fid == 1 else 3)])
                db.executemany("""INSERT INTO status_samples
                               (fight_id,net_id,status_kind,sample_idx,stream_time_ms,value)
                               VALUES (?,77,'supply',?,?,?)""",
                               [(fid, 0, 1750, 450), (fid, 1, 1100, 550), (fid, 2, 2000, 0)])
                db.commit()
            sites = {row["fight_id"]: row for row in repo.supply_sites(1)}
            self.assertEqual(set(sites), {1, 2})
            self.assertEqual(sites[1]["map_z"], -50)
            self.assertEqual(sites[1]["stock_kg"], 450)
            self.assertAlmostEqual(sites[1]["battle_s"], .65)
            self.assertIsNone(sites[2]["x"])
            self.assertIsNone(sites[2]["stock_kg"])
