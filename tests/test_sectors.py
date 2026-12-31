import unittest

from ba_analyzer.analytics.force_density import objective_sectors, sector_density
from ba_analyzer.parser.catalog import StaticCatalog
from tests.test_force_density import position


def zone(uid, x, z=-500):
    return {"uid": uid, "name": str(uid), "outline": [[x-5, z-5], [x+5, z-5], [x, z+10]]}


class SectorTests(unittest.TestCase):
    def setUp(self):
        self.info = {"bounds": {"xmin": 0, "xmax": 2000, "zmin": -1000, "zmax": 0},
                     "objectives": [zone(1, 500), zone(2, 1500)]}
        self.catalog = StaticCatalog()
        self.catalog.units = {1: {"type": "Infantry"}, 2: {"type": "Plane"}}
        self.players = [{"player_id": p, "team_id": p - 1} for p in (1, 2)]
        self.units = [{"net_id": n, "unit_type_id": 1 if n != 4 else 2, "base_cost": c}
                      for n, c in [(1, 300), (2, 100), (3, 200), (4, 900)]]
        self.rows = [position(n, t, p, x, 500) for n, t, p, x in
                     [(1, 1, 1, 500), (2, 1, 1, 1000), (3, 1, 2, 600), (4, 2, 2, 400)]]
        self.loss = {"event_type": "death", "victim_net_id": 1, "victim_cost": 300,
                     "victim_team": 0, "map_x": 450, "map_z": -500, "event_id": "death:1"}

    def run_sectors(self, after, events, objectives=(), duration=10):
        samples = [("before", 0, self.rows), ("during", 20, self.rows), ("end", 25, after)]
        engagement = {"events": events, "start_s": 15, "end_s": 15 + duration, "center_x": 450, "center_z": -500}
        return sector_density(self.info, samples, self.units, self.players, self.catalog, engagement, objectives)

    def test_partition_map_and_clip_oblique_boundaries(self):
        self.assertEqual([s["area_km2"] for s in objective_sectors(self.info)], [1, 1])
        self.info["objectives"].append(zone(3, 1250, -720))
        self.assertAlmostEqual(sum(s["area_km2"] for s in objective_sectors(self.info)), 2)
        self.info["objectives"].append(zone(4, 1250, -720))
        self.assertEqual(objective_sectors(self.info), [])
        self.assertEqual(objective_sectors(None), [])
        self.assertEqual(objective_sectors({"bounds": {}}), [])

    def test_tie_once_ground_only_and_losses_deduplicated(self):
        extra = [position(5, 1, 1, 1001, 500), position(6, 1, 1, 2001, 500)]
        left, right = self.run_sectors(self.rows[1:] + extra, [self.loss, self.loss])
        self.assertTrue(left["primary"])
        self.assertEqual(left["assessment"]["status"], "collapse")
        self.assertEqual(left["loss_points"], [300, 0])
        self.assertEqual(left["snapshots"][0]["teams"][0]["density_points_per_km2"], 400)
        self.assertEqual(left["snapshots"][2]["teams"][0]["unit_net_ids"], [2])
        self.assertEqual(right["snapshots"][2]["teams"][0]["unit_net_ids"], [5])
        self.assertEqual(right["loss_points"], [0, 0])
        self.assertEqual(self.run_sectors(self.rows[1:], [])[0]["assessment"]["status"], "no_signal")

    def test_holding_requires_time_contact_and_exchange_or_control(self):
        hit = dict(self.loss, event_type="damage")
        capture = {"zone_id": 1, "battle_s": 0, "owner_team": 1, "taken": True}
        neutral = dict(capture, battle_s=25, taken=False)
        for events, objectives, duration, expected in [
            ([hit], [capture], 10, "holding"), ([hit], [capture, neutral], 10, "no_signal"),
            ([], [capture], 10, "no_signal"), ([self.loss], [], 9, "no_signal"),
            ([self.loss], [], 10, "holding"),
        ]:
            result = self.run_sectors(self.rows, events, objectives, duration)[0]
            self.assertEqual(result["assessment"]["status"], expected)
        self.units[0]["base_cost"] = 0
        self.assertEqual(self.run_sectors(self.rows, [hit], [capture])[0]["assessment"]["status"], "incomplete")
