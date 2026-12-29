from pathlib import Path
import unittest

from ba_analyzer.pipeline import inspect_replay


SAMPLE = Path("samples/fight_10348003.replay.zip")


@unittest.skipUnless(SAMPLE.is_file(), "real replay sample is not available")
class RealReplayTests(unittest.TestCase):
    def test_json_model_matches_known_sample(self) -> None:
        result = inspect_replay(SAMPLE)
        match = result.match
        self.assertEqual(match.fight_id, 10348003)
        self.assertEqual(match.client_version, "1.5.0.2")
        self.assertEqual(len(match.players), 10)
        self.assertEqual(len(match.units), 582)
        self.assertEqual(len(match.unit_deaths), 329)
        self.assertEqual({player.team_id for player in match.players}, {0, 1})
        self.assertTrue(all(unit.owner_player_id in {p.player_id for p in match.players} for unit in match.units))


if __name__ == "__main__":
    unittest.main()
