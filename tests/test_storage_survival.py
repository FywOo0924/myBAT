from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from ba_analyzer.analytics.survival import (
    ZeroValueDeathRule,
    find_zero_value_deaths,
    survival_histogram,
)
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.pipeline import import_replay
from ba_analyzer.storage.repository import ReplayRepository
from tests.helpers import replay_documents, write_replay


class StorageAndSurvivalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.replay = write_replay(self.root / "sample.zip")
        self.match = parse_match(load_replay(self.replay))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_zero_value_rule_and_histogram(self) -> None:
        flagged = find_zero_value_deaths(self.match.units)
        self.assertEqual([unit.net_id for unit in flagged], [10])
        self.assertEqual(find_zero_value_deaths(self.match.units, player_id=2), ())
        permissive = ZeroValueDeathRule(min_cost=201)
        self.assertEqual(find_zero_value_deaths(self.match.units, rule=permissive), ())
        histogram = survival_histogram(self.match.units)
        self.assertEqual(histogram[501]["0-30s"], 1)
        self.assertEqual(histogram[177]["survived"], 1)

    def test_negative_lifetime_is_unknown_not_zero_value(self) -> None:
        docs = replay_documents()
        stats = docs["replay_model"]["Details"]["FightStatistic"]["Data"]["1"]["UnitData"]["10"]
        stats["SpawnTime"] = 1010
        stats["DeathTime"] = 1005
        replay = write_replay(self.root / "negative-lifetime.zip", docs)
        match = parse_match(load_replay(replay))
        unit = next(item for item in match.units if item.net_id == 10)
        self.assertIsNone(unit.survival_s)
        self.assertEqual(find_zero_value_deaths(match.units), ())
        self.assertEqual(survival_histogram(match.units)[501]["unknown"], 1)

    def test_newer_database_schema_is_rejected_not_downgraded(self) -> None:
        import sqlite3

        database = self.root / "future.db"
        with sqlite3.connect(database) as connection:
            connection.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(RuntimeError, "newer than supported"):
            ReplayRepository(database)
        with sqlite3.connect(database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 99)

    def test_import_is_idempotent_and_preserves_flags(self) -> None:
        database = self.root / "analysis.db"
        first = import_replay(self.replay, database)
        second = import_replay(self.replay, database)
        self.assertEqual([unit.net_id for unit in first.zero_value_deaths], [10])
        self.assertEqual(len(second.match.units), 2)
        with ReplayRepository(database) as repository:
            self.assertEqual(repository.count_matches(), 1)
            self.assertEqual(len(repository.list_players(42)), 2)
            units = repository.list_units(42)
            self.assertEqual(len(units), 2)
            death_count = repository.connection.execute(
                "SELECT COUNT(*) FROM unit_deaths WHERE fight_id = 42"
            ).fetchone()[0]
            self.assertEqual(death_count, 1)
            flagged = [row["net_id"] for row in units if row["is_zero_value_death"]]
            self.assertEqual(flagged, [10])
            unit = next(row for row in units if row["net_id"] == 10)
            self.assertEqual(unit["spawn_s"], 10)
            self.assertEqual(unit["death_s"], 20)
            self.assertEqual(unit["remove_reason"], "killed")


if __name__ == "__main__":
    unittest.main()
