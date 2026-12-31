import copy
import importlib.util
import math
import unittest

from ba_analyzer.analytics.sightlines import reverse_sightlines
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.terrain.loader import TerrainGrid, TerrainModel


def sample(kind, team, net, x, z, ammo=None):
    return {"fight_id": 100, "net_id": net, "kind": kind, "team_id": team,
            "unit_name": kind, "x": x, "map_z": z, "ammo_id": ammo, "stream_ms": 123,
            "ammo_name": {1: "A", 2: "B"}.get(ammo), "elo_before": 1200,
            "phase": 2, "control": "even"}


class SightlineTests(unittest.TestCase):
    def setUp(self):
        self.catalog = StaticCatalog()
        self.catalog.units = {
            10: {"weapons": [{"a": "A", "min": 50, "r": [400], "g": True}]},
            11: {"weapons": [{"a": "B", "min": 200, "r": [800]}]},
            12: {"vision": [550]},
        }
        self.catalog.ammo = {1: {"kind": "missile", "name": "A"},
                             2: {"kind": "indirect", "name": "B", "aoe": 25, "speed": 250}}
        self.atgm = sample("atgm", 1, 1, 100, -100, 1)
        self.gun = sample("artillery", 0, 2, 400, -500, 2)
        self.gun["phase"] = 1
        self.report = {"sites": [self.atgm, self.gun],
                       "loadouts": {1: (10, ()), 2: (11, ()), 3: (12, ())}}

    def lookup(self, x=500, terrain=None, **filters):
        return reverse_sightlines([self.report], self.catalog, terrain, (x, -100), 0, **filters)

    def test_range_endpoints_side_and_distance_to_candidate(self):
        for x in [150, 500]:
            result = self.lookup(x, phase=2, elo_min=1200)
            site, = result["candidates"]
            self.assertEqual(site["distance_m"], x - 100)
            self.assertEqual(site["los"]["status"], "unknown")
            gun, = site["guns"]
            self.assertEqual(gun["distance_m"], 500)
            self.assertEqual(gun["flight_s"], 2)
        for x in [149, 501, 100]:
            self.assertFalse(self.lookup(x)["candidates"])
        self.assertFalse(self.lookup(phase=1)["candidates"])
        self.assertFalse(self.lookup(elo_max=1200)["candidates"])
        self.assertFalse(self.lookup(control="leading")["candidates"])
        self.gun["team_id"] = 1
        self.assertFalse(self.lookup()["candidates"][0]["guns"])
        self.atgm["team_id"] = 0
        self.assertFalse(self.lookup()["candidates"])

    def test_select_after_range_check_and_deduplicate_by_match_and_unit(self):
        hits = [self.atgm.copy(), self.atgm.copy(), dict(self.atgm, x=25)]
        self.atgm.update(x=25, observations=hits)
        self.gun["observations"] = [self.gun.copy(), self.gun.copy()]
        second = copy.deepcopy(self.report)
        for site in second["sites"]:
            site["fight_id"] = 101
        result = reverse_sightlines([self.report, second], self.catalog, None, (500, -100), 0)
        site, = result["candidates"]
        self.assertEqual((site["match_count"], site["unit_count"], site["x"]), (2, 2, 100))
        gun, = site["guns"]
        self.assertEqual((gun["match_count"], gun["unit_count"]), (2, 2))
        self.assertNotIn("observations", site)

    def test_loadout_range_and_unknown_or_unsupported_ammo(self):
        self.catalog.units[10]["mods"] = [{"def": 1, "opts": [{"id": 1}, {"id": 2, "rep": True,
            "w": [{"a": "A", "min": 50, "r": [600], "g": True}]}]}]
        self.report["loadouts"][1] = (10, (2,))
        self.assertEqual(self.lookup(700)["candidate_count"], 1)
        for speed in [0, None, math.inf]:
            self.catalog.ammo[2]["speed"] = speed
            self.assertIsNone(self.lookup()["candidates"][0]["guns"][0]["flight_s"])
        for key, value in [("aoe", 0), ("kind", "shell"), ("name", "mismatch")]:
            original = self.catalog.ammo[2][key]
            self.catalog.ammo[2][key] = value
            self.assertFalse(self.lookup()["candidates"][0]["guns"])
            self.catalog.ammo[2][key] = original
        self.report["loadouts"].clear()
        self.assertEqual(self.lookup()["diagnostics"]["range_unknown"], 2)

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "terrain extra unavailable")
    def test_structure_and_terrain_obstruction_and_forest_visibility(self):
        import numpy as np
        def grid():
            return TerrainGrid(np.zeros((20, 80)), 0, -200, 10)
        terrain = TerrainModel(grid(), grid(), grid())
        self.report["sites"].append(sample("recon", 1, 3, 100, -100))
        self.assertEqual(self.lookup(terrain=terrain)["candidate_count"], 2)
        terrain.structures.data[:, 20] = 25
        self.assertEqual(self.lookup(terrain=terrain)["diagnostics"]["structure_blocked"], 2)
        terrain.structures.data[:, 20] = 0
        terrain.ground.data[:, 20] = 25
        self.assertEqual(self.lookup(terrain=terrain)["diagnostics"]["terrain_blocked"], 2)
        terrain.ground.data[:, 20] = 0
        terrain.landcover.data[:] = 2
        result = self.lookup(terrain=terrain)
        self.assertEqual(result["diagnostics"]["vision_exceeded"], 1)
        self.assertEqual(result["candidates"][0]["kind"], "atgm")
        self.assertEqual(result["candidates"][0]["los"]["status"], "clear")

    def test_invalid_coordinates_and_team(self):
        for x, team in [(math.nan, 1), (math.inf, 0), (0, 2)]:
            with self.assertRaises(ValueError):
                reverse_sightlines([], self.catalog, None, (x, 0), team)
