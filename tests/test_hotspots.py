from __future__ import annotations

import json
import math
import unittest

from ba_analyzer.analytics.hotspots import supply_hotspots


def supply(fight_id, net_id, x, map_z, exploded=False):
    return {
        "fight_id": fight_id,
        "net_id": net_id,
        "x": x,
        "map_z": map_z,
        "exploded": exploded,
    }


class SupplyHotspotsTests(unittest.TestCase):
    def test_ranks_by_distinct_matches_then_sites_then_grid_order(self):
        sites = [
            supply(20, 4, 12, 15),
            supply(10, 4, 200, 240, exploded=True),
            supply(30, 6, 560, 1),
            supply(30, 7, 575, 50, exploded=True),
            supply(30, 8, 635, 1),
            supply(20, 5, 350, 120, exploded=True),
            supply(10, 5, 349, -40),
        ]

        result = supply_hotspots(iter(sites))

        self.assertEqual(result, {
            "cell_m": 250,
            "site_count": 7,
            "unlocated_count": 0,
            "match_count": 3,
            "cells": [
                {"center_x": 125, "center_z": 125, "site_count": 2, "match_count": 2,
                 "explosion_count": 1, "fight_ids": [10, 20]},
                {"center_x": 625, "center_z": 125, "site_count": 3, "match_count": 1,
                 "explosion_count": 1, "fight_ids": [30]},
                {"center_x": 375, "center_z": -125, "site_count": 1, "match_count": 1,
                 "explosion_count": 0, "fight_ids": [10]},
                {"center_x": 375, "center_z": 125, "site_count": 1, "match_count": 1,
                 "explosion_count": 1, "fight_ids": [20]},
            ],
        })
        self.assertEqual(result, supply_hotspots(reversed(sites)))
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))

    def test_uses_floor_for_both_axes_and_preserves_bax_coordinates(self):
        sites = [
            supply(10, 1, -101, -100),
            supply(10, 2, -100, -0.01),
            supply(10, 3, 0, 0),
            supply(10, 4, 99.99, 99.99),
            supply(10, 5, 100, 100),
        ]

        result = supply_hotspots(sites, cell_m=100)

        self.assertEqual(result["cell_m"], 100)
        self.assertEqual([
            (cell["center_x"], cell["center_z"], cell["site_count"]) for cell in result["cells"]
        ], [(50, 50, 2), (-150, -50, 1), (-50, -50, 1), (150, 150, 1)])

    def test_deduplicates_and_counts_unlocated_sites_once(self):
        sites = [
            supply(10, 1, None, 1, exploded=True),
            supply(10, 1, 2, 3),
            supply(10, 1, 2, 3),
            supply(10, 1, 4, 5, exploded=True),
            supply(20, 1, math.inf, 2, exploded=True),
            supply(20, 1, None, 2),
            supply(20, 2, 1, math.nan),
            supply(30, 1, "25", 2),
            supply(30, 2, 1, False),
            supply(40, 1, 1, 1),
            supply(40, 1, 1, 251),
            {"fight_id": 40, "net_id": 2, "exploded": False},
        ]

        result = supply_hotspots(sites)

        self.assertEqual(result["site_count"], 1)
        self.assertEqual(result["unlocated_count"], 6)
        self.assertEqual(result["match_count"], 1)
        self.assertEqual(result["cells"], [
            {"center_x": 125, "center_z": 125, "site_count": 1, "match_count": 1,
             "explosion_count": 1, "fight_ids": [10]},
        ])
        self.assertEqual(result, supply_hotspots(reversed(sites)))

    def test_empty_and_unlocated_inputs(self):
        self.assertEqual(supply_hotspots([]), {
            "cell_m": 250, "site_count": 0, "unlocated_count": 0, "match_count": 0, "cells": [],
        })
        self.assertEqual(supply_hotspots([supply(10, 1, 0, None)]), {
            "cell_m": 250, "site_count": 0, "unlocated_count": 1, "match_count": 0, "cells": [],
        })

    def test_rejects_invalid_cell_size(self):
        for size in (0, -5, math.nan, math.inf, True, None, "250"):
            with self.subTest(size=size), self.assertRaises(ValueError):
                supply_hotspots([], cell_m=size)
