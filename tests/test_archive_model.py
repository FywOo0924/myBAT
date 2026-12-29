from __future__ import annotations

import copy
from pathlib import Path
import tempfile
import unittest

from ba_analyzer.parser.archive import ReplayFormatError, load_replay
from ba_analyzer.parser.model_parser import parse_match
from tests.helpers import replay_documents, write_replay


class ArchiveAndModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_load_and_normalize(self) -> None:
        path = write_replay(self.root / "sample.replay.zip")
        bundle = load_replay(path, check_crc=True)
        match = parse_match(bundle)
        self.assertEqual(match.fight_id, 42)
        self.assertEqual(match.map_scene, "TestScene")
        self.assertEqual(len(match.players), 2)
        self.assertEqual(match.player(1).spec_ids, (3, 4))
        self.assertEqual(match.player(2).team_id, 1)
        self.assertEqual(len(match.units), 2)
        unit = next(item for item in match.units if item.net_id == 10)
        self.assertEqual(unit.option_ids, (8, 9))
        self.assertEqual(unit.survival_s, 10)
        self.assertEqual(unit.remove_reason, "killed")
        self.assertEqual(match.unit_deaths[0].killer_net_id, 11)
        self.assertEqual(bundle.read_stream(), b"")

    def test_reject_unsupported_version(self) -> None:
        docs = copy.deepcopy(replay_documents())
        docs["manifest"]["formatVersion"] = 2
        path = write_replay(self.root / "bad-version.zip", docs)
        with self.assertRaisesRegex(ReplayFormatError, "formatVersion"):
            load_replay(path)

    def test_reject_manifest_path_traversal(self) -> None:
        docs = copy.deepcopy(replay_documents())
        docs["manifest"]["streamPath"] = "../session.bin"
        path = write_replay(self.root / "bad-path.zip", docs)
        with self.assertRaisesRegex(ReplayFormatError, "Unsafe"):
            load_replay(path)

    def test_null_options_fall_back_to_unit_statistics(self) -> None:
        docs = copy.deepcopy(replay_documents())
        docs["replay_model"]["Details"]["UnitInfos"][0]["Options"] = None
        docs["replay_model"]["Details"]["FightStatistic"]["Data"]["1"]["UnitData"]["10"]["OptionIds"] = [7, 8]
        path = write_replay(self.root / "null-options.zip", docs)
        match = parse_match(load_replay(path))
        unit = next(item for item in match.units if item.net_id == 10)
        self.assertEqual(unit.option_ids, (7, 8))

    def test_duplicate_net_id_is_rejected_during_parsing(self) -> None:
        docs = copy.deepcopy(replay_documents())
        units = docs["replay_model"]["Details"]["Units"]
        units["duplicate-key"] = {"NetId": 10, "InfoIndex": 0, "ClientId": 1}
        path = write_replay(self.root / "duplicate-net-id.zip", docs)
        with self.assertRaisesRegex(ReplayFormatError, "Duplicate NetId 10"):
            parse_match(load_replay(path))

    def test_not_a_zip(self) -> None:
        path = self.root / "plain.zip"
        path.write_text("not a zip")
        with self.assertRaises(ReplayFormatError):
            load_replay(path)


if __name__ == "__main__":
    unittest.main()
