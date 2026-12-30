from __future__ import annotations

from contextlib import ExitStack
import importlib.util
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from ba_analyzer.pipeline import import_replay
from ba_analyzer.setup_local import watch_replays
from ba_analyzer.storage.repository import ReplayRepository
from tests.helpers import replay_documents, write_replay
from tests.test_semantic import bytes_field, signed, spawn_body, varint, vint_field
from tests.test_stream_parser import make_message, make_record


def replay_fixture(path: Path, *, fight_id: int, winner: int = 0) -> Path:
    docs = replay_documents()
    docs["metadata"]["fightId"] = fight_id
    model = docs["replay_model"]
    model["WinnerTeam"] = winner
    model["Details"]["UnitInfos"][0]["Options"] = []

    def event(time_ms: int, kind: int, subtype: int, body: bytes) -> bytes:
        return make_record(time_ms=time_ms, message=make_message(kind, subtype, body))

    def victim_health(value: float) -> bytes:
        payload = b"\xa2\x01\x04" + struct.pack("<f", value)
        return b"\x01\x04\x01" + signed(10) + varint(len(payload)) + payload

    shot = vint_field(3, 90) + vint_field(6, 10)
    envelope = vint_field(1, 101) + bytes_field(3, bytes_field(1, shot))
    shot_body = signed(11) + varint(7) + varint(len(envelope) + 1) + envelope
    records = (
        event(0, 0x00, 0x98, b"\x0a"),
        event(60000, 0x00, 0x98, b"\x14"),
        event(65000, 0xD2, 0, spawn_body(net_id=11, owner=2)),
        event(69000, 0xD2, 0, spawn_body("GhostRoot", net_id=20, owner=1)),
        event(70000, 0xD2, 0, spawn_body(net_id=10, owner=1)),
        event(70001, 0xDD, 0, victim_health(10.0)),
        event(79000, 0x02, 0x64, shot_body),
        event(80000, 0xDD, 0, victim_health(0.0)),
        event(260000, 0x00, 0x98, b"\x1e"),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        for name, data in docs.items():
            archive.writestr(f"{name}.json", json.dumps(data))
        archive.writestr("stream/session.bin", b"".join(records))
    return path


class AtomicImportTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.replay = replay_fixture(self.root / "sample.replay.zip", fight_id=42)
        self.db = self.root / "replays.db"
        self.assets = self.root / "assets"

    def test_basic_reimport_preserves_clock_semantics_and_tactics(self) -> None:
        import_replay(self.replay, self.db, include_tactics=True, assets_root=self.assets)
        import_replay(self.replay, self.db, include_stream=True, assets_root=self.assets)
        with ReplayRepository(self.db) as repo:
            self.assertEqual(repo.get_match(42)["battle_start_stream_ms"], 60000)
            self.assertEqual(repo.semantic_counts(42)["shots"], 1)
            self.assertEqual(repo.get_analysis_run(42)["engagement_count"], 1)

    def test_late_write_failure_keeps_previous_analysis_and_rolls_back_new_match(self) -> None:
        import_replay(self.replay, self.db, include_tactics=True, assets_root=self.assets)
        with ReplayRepository(self.db) as repo:
            previous_match = repo.get_match(42)
            previous_semantic = repo.semantic_counts(42)
            previous_analysis = repo.get_analysis_run(42)
            repo.connection.execute(
                """CREATE TRIGGER fail_analysis_insert BEFORE INSERT ON analysis_runs BEGIN
                   SELECT RAISE(ABORT, 'simulated analysis write failure'); END"""
            )
        for fight_id in (42, 43):
            incoming = replay_fixture(self.root / f"incoming-{fight_id}.replay.zip", fight_id=fight_id, winner=1)
            with self.subTest(fight_id=fight_id), self.assertRaisesRegex(sqlite3.IntegrityError, "simulated analysis write failure"):
                import_replay(incoming, self.db, include_tactics=True, assets_root=self.assets)
        with ReplayRepository(self.db) as repo:
            self.assertEqual(repo.get_match(42), previous_match)
            self.assertEqual(repo.semantic_counts(42), previous_semantic)
            self.assertEqual(repo.get_analysis_run(42), previous_analysis)
            self.assertIsNone(repo.get_match(43))


class ReplayWatcherTests(unittest.TestCase):
    def test_waits_for_stable_replay_and_imports_only_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            replay = root / "new.replay.zip"
            replay.write_bytes(b"partial")
            stop = Event()
            polls = 0

            def advance(_interval: float) -> None:
                nonlocal polls
                polls += 1
                if polls == 1:
                    replay.write_bytes(b"complete")
                if polls == 5:
                    stop.set()

            with (
                patch.object(stop, "wait", side_effect=advance),
                patch("ba_analyzer.setup_local.replay_directories", return_value=[root]),
                patch("ba_analyzer.setup_local.prepare_local") as prepare,
            ):
                watch_replays(stop, root / "db.sqlite", root / "assets")
            prepare.assert_called_once_with(root / "db.sqlite", root / "assets", [replay])


@unittest.skipUnless(
    importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"),
    "FastAPI and HTTPX test client are not installed",
)
class ReviewApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi.testclient import TestClient
        from ba_analyzer.web.api import create_app

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "replays.db"
        self.assets = self.root / "assets"
        requests = ExitStack()
        self.addCleanup(requests.close)
        self.client = requests.enter_context(TestClient(create_app(self.db, assets_root=self.assets)))

    def upload(self, path: Path):
        return self.client.post(
            "/api/import",
            content=path.read_bytes(),
            headers={"Content-Type": "application/zip", "X-Replay-Filename": path.name},
        )

    def test_two_uploads_with_same_filename_and_ids_inside_each_replay_stay_isolated(self) -> None:
        first = replay_fixture(self.root / "first" / "sample.replay.zip", fight_id=42, winner=0)
        second = replay_fixture(self.root / "second" / "sample.replay.zip", fight_id=43, winner=1)
        for replay, fight_id in ((first, 42), (second, 43), (first, 42)):
            response = self.upload(replay)
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()["fight_id"], fight_id)

        matches = self.client.get("/api/matches").json()
        self.assertEqual({row["fight_id"]: row["winner_team"] for row in matches}, {42: 0, 43: 1})
        for fight_id in (42, 43):
            match_url = f"/api/matches/{fight_id}"
            response = self.client.get(f"{match_url}/review?player_id=1")
            self.assertEqual(response.status_code, 200, response.text)
            review = response.json()
            self.assertEqual(review["player_id"], 1)
            self.assertEqual(review["provenance"]["clock"]["battle_start_stream_ms"], 60000)
            self.assertEqual(self.client.get(f"{match_url}/review?player_id=999").status_code, 404)
            detail = self.client.get(match_url).json()
            self.assertEqual(review["provenance"]["replay_sha256"], detail["match"]["replay_sha256"])
            self.assertEqual(detail["semantic"]["shots"], 1)
            self.assertEqual(detail["analysis"]["engagement_count"], 1)
            opening = self.client.get(f"{match_url}/opening").json()
            self.assertEqual(len(opening["purchases"]), 1)
            self.assertEqual(opening["purchases"][0]["linked_unit_net_id"], 10)
            self.assertEqual(opening["purchases"][0]["cost_source"], "replay_linked")
            engagements = self.client.get(f"{match_url}/engagements").json()
            self.assertEqual(len(engagements), 1)
            engagement_url = f"{match_url}/engagements/{engagements[0]['engagement_id']}"
            self.assertEqual(review["moments"][0]["engagement_id"], engagements[0]["engagement_id"])
            evidence = self.client.get(engagement_url).json()["events"]
            self.assertEqual({row["event_id"] for row in evidence}, {"shot:000000", "damage:000000", "death:000000"})
            damage = next(row for row in evidence if row["event_id"] == "damage:000000")
            self.assertIsNone(damage["unit_net_id"])
            self.assertEqual(damage["target_net_id"], 10)
            roi = self.client.get(f"{match_url}/roi?player_id=2").json()
            self.assertEqual([row["net_id"] for row in roi], [11])
            self.assertEqual(roi[0]["kill_count"], 1)
            self.assertAlmostEqual(
                roi[0]["estimated_damage_value"],
                roi[0]["confidence_weighted_direct_value"] + roi[0]["residual_estimated_value"],
            )
            (attribution,) = self.client.get(f"{match_url}/roi/11/evidence").json()
            self.assertEqual((attribution["shot_idx"], attribution["damage_idx"], attribution["victim_net_id"]), (0, 0, 10))
            self.assertEqual((attribution["shot_s"], attribution["battle_s"]), (19, 20))
            self.assertLess(attribution["attribution_confidence"], 1)

    def test_malformed_upload_leaves_no_match_or_archived_file(self) -> None:
        invalid_zip = self.root / "invalid.replay.zip"
        invalid_zip.write_bytes(b"not a zip")
        invalid_replay = self.root / "not-a-replay.zip"
        with ZipFile(invalid_replay, "w") as archive:
            archive.writestr("notes.txt", "A valid ZIP without replay documents")
        missing_clock = write_replay(self.root / "missing-clock.replay.zip")
        for replay in (invalid_zip, invalid_replay, missing_clock):
            with self.subTest(replay=replay.name):
                response = self.upload(replay)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(self.client.get("/api/matches").json(), [])
                self.assertEqual(list((self.root / "replays").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
