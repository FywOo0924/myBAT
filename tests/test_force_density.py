from __future__ import annotations

import json
import math
import unittest

from ba_analyzer.analytics.force_density import summarize_force_density
from ba_analyzer.parser.catalog import StaticCatalog


def position(net_id, type_id, player_id, x=1000, z=750):
    return {
        "net_id": net_id,
        "unit_type_id": type_id,
        "owner_player_id": player_id,
        "x": x,
        "z": z,
        "battle_s": 1,
    }


class ForceDensityTests(unittest.TestCase):
    def setUp(self):
        self.catalog = StaticCatalog()
        self.catalog.units = {
            10: {"type": "Vehicle", "cat": "Support", "cost": 140},
            11: {"type": "Infantry", "cat": "Recon", "cost": 80},
            12: {"type": "Plane", "cat": "Recon", "cost": 275},
            13: {"type": "Helicopter", "cat": "Helicopters", "cost": 350},
        }
        self.catalog.fallback_names = {14: "Legacy unit"}
        self.players = [{"player_id": 4, "team_id": 0}, {"player_id": 5, "team_id": 1}]

    def summarize(self, rows, units=(), **kwargs):
        params = {"center_x": 1000, "center_z": -750, "radius_m": 500, "battle_s": 400}
        params.update(kwargs)
        return summarize_force_density(rows, units, self.players, self.catalog, **params)

    def test_uses_map_coordinates_circle_boundary_and_recognized_ground_types(self):
        rows = [
            position(7, 11, 5, 1300, 1150),
            position(3, 10, 4, 1000, 750),
            position(2, 10, 4, 1300, 1150.01),
            position(1, 10, 4, 1000, -750),
            position(4, 12, 4),
            position(5, 13, 5),
            position(6, 10, 5, None),
            position(8, 10, 5, z=math.inf),
            position(9, 10, 4, 900, 750),
        ]
        units = [{"net_id": net_id, "base_cost": cost} for net_id, cost in [(3, 250), (7, 80), (9, 110)]]
        result = self.summarize(rows, units)
        alpha, bravo = result["teams"]

        self.assertEqual(result["battle_s"], 400)
        self.assertEqual(alpha["unit_net_ids"], [3, 9])
        self.assertEqual(alpha["unit_count"], 2)
        self.assertEqual(bravo["unit_net_ids"], [7])
        self.assertEqual(alpha["known_cost_points"], 360)
        self.assertAlmostEqual(alpha["density_points_per_km2"], 360 / (math.pi / 4))
        self.assertAlmostEqual(bravo["density_points_per_km2"], 80 / (math.pi / 4))
        self.assertEqual(result["alpha_bravo_ratio"], 4.5)
        self.assertEqual(result["unknown_type_count"], 0)

    def test_reports_unknown_type_cost_and_team_separately(self):
        rows = [
            position(2, 14, 4),
            position(1, None, 5),
            position(6, 10, 99),
            position(3, 10, 4),
            position(7, None, 4),
            position(4, 11, 5),
            position(5, 10, 5),
        ]
        units = [
            {"net_id": 5, "base_cost": -1},
            {"net_id": 4, "base_cost": 0},
            {"net_id": 6, "base_cost": 250},
            {"net_id": 7, "base_cost": 150, "unit_type_id": 11},
        ]
        result = self.summarize(rows, units)
        alpha, bravo = result["teams"]

        self.assertEqual(result["unknown_type_count"], 2)
        self.assertEqual(result["unknown_type_unit_net_ids"], [1, 2])
        self.assertEqual(result["unknown_cost_count"], 3)
        self.assertEqual(result["unknown_cost_unit_net_ids"], [3, 4, 5])
        self.assertEqual(result["unknown_team_count"], 1)
        self.assertEqual(result["unknown_team_unit_net_ids"], [6])
        self.assertEqual((alpha["unit_net_ids"], bravo["unit_net_ids"]), ([3, 7], [4, 5]))
        self.assertEqual((alpha["unknown_cost_count"], bravo["unknown_cost_count"]), (1, 2))
        self.assertEqual((alpha["known_cost_points"], bravo["known_cost_points"]), (150, 0))
        self.assertIsNone(result["alpha_bravo_ratio"])

    def test_empty_snapshot_still_lists_both_teams_and_has_no_ratio(self):
        result = self.summarize([], battle_s=-12)
        self.assertEqual(result["battle_s"], -12)
        self.assertEqual([team["team_id"] for team in result["teams"]], [0, 1])
        self.assertEqual([team["unit_count"] for team in result["teams"]], [0, 0])
        self.assertEqual([team["density_points_per_km2"] for team in result["teams"]], [0, 0])
        self.assertIsNone(result["alpha_bravo_ratio"])
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

        bravo_only = self.summarize([position(7, 11, 5)], [{"net_id": 7, "base_cost": 80}])
        self.assertEqual(bravo_only["alpha_bravo_ratio"], 0)

    def test_rejects_invalid_circle_and_snapshot_time(self):
        for invalid in (
            {"radius_m": 0},
            {"radius_m": -1},
            {"radius_m": math.inf},
            {"radius_m": math.nan},
            {"center_x": math.nan},
            {"center_z": math.inf},
            {"battle_s": math.inf},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.summarize([], **invalid)


if __name__ == "__main__":
    unittest.main()
