from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import unittest

from ba_analyzer.storage.repository import ANALYSIS_VERSION


SAMPLE_DB = Path("data/ba_analyzer.db")
SAMPLE_MAP = Path("assets/maps/nuclearlenin/minimap.jpg")


@unittest.skipUnless(importlib.util.find_spec("fastapi") is not None, "FastAPI web extra is not installed")
@unittest.skipUnless(SAMPLE_DB.is_file() and SAMPLE_MAP.is_file(), "imported sample and map assets are not available")
class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from fastapi.testclient import TestClient
        from ba_analyzer.web.api import create_app

        cls.client = TestClient(create_app(SAMPLE_DB))

    def test_health_matches_and_static_page(self) -> None:
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        matches = self.client.get("/api/matches").json()
        self.assertIn(10348003, {row["fight_id"] for row in matches})
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("战术复盘台", page.text)
        self.assertEqual(self.client.get("/api/matches/999999999").status_code, 404)

    def test_match_detail_has_names_specs_and_map(self) -> None:
        detail = self.client.get("/api/matches/10348003").json()
        self.assertEqual(len(detail["players"]), 10)
        self.assertEqual(detail["semantic"]["entities"], 1522)
        self.assertEqual(detail["semantic"]["objectives"], 34)
        self.assertEqual(detail["map"]["scene"], "NuclearLenin")
        self.assertEqual(len(detail["map"]["objectives"]), 9)
        self.assertTrue(all(len(player["spec_ids"]) == 2 for player in detail["players"]))
        units = self.client.get("/api/matches/10348003/units").json()
        self.assertEqual(len(units), 582)
        self.assertTrue(any(unit["name"] == "Leopard 2A8" for unit in units))

    def test_tactical_analysis_endpoints(self) -> None:
        opening = self.client.get("/api/matches/10348003/opening").json()
        self.assertEqual(len(opening["summaries"]), 10)
        self.assertEqual(len(opening["purchases"]), 82)
        self.assertEqual(sum(bool(row["linked_unit_net_id"]) for row in opening["purchases"]), 79)
        engagements = self.client.get("/api/matches/10348003/engagements").json()
        self.assertEqual(len(engagements), 482)
        self.assertTrue(engagements[0]["event_ids"])
        self.assertTrue(engagements[0]["nearest_objective"])
        roi = self.client.get("/api/matches/10348003/roi").json()
        self.assertEqual(len(roi), 582)
        self.assertTrue(all("name" in row for row in roi))
        detail = self.client.get("/api/matches/10348003").json()
        self.assertEqual(detail["analysis"]["analysis_version"], ANALYSIS_VERSION)
        self.assertIn("supply", detail["analysis"]["diagnostics"]["combat"])

    def test_timeline_positions_and_minimap(self) -> None:
        timeline = self.client.get("/api/matches/10348003/timeline").json()
        self.assertEqual(len(timeline["deaths"]), 329)
        self.assertEqual(len(timeline["objectives"]), 34)
        first = timeline["deaths"][0]
        self.assertEqual(first["battle_s"], 34)
        self.assertEqual(first["stream_time_ms"], 93999)
        self.assertEqual(first["victim_name"], "F/A-18C Hornet")
        self.assertIsNotNone(first["map_x"])
        positions = self.client.get("/api/matches/10348003/positions?t=85.6").json()["positions"]
        self.assertGreater(len(positions), 50)
        self.assertTrue(all(position["map_z"] <= 0 for position in positions))
        self.assertTrue(all({"category", "role", "type"} <= position.keys() for position in positions))
        symbols = self.client.get("/static/map_symbols.js")
        self.assertEqual(symbols.status_code, 200)
        self.assertIn("BAMapSymbols", symbols.text)
        image = self.client.get("/api/maps/nuclearlenin/minimap.jpg")
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/jpeg")
        self.assertEqual(self.client.get("/api/maps/../minimap.jpg").status_code, 404)

    def test_economy_agrees_with_players_and_score_update_times(self) -> None:
        detail = self.client.get("/api/matches/10348003").json()
        economy = detail["analysis"]["diagnostics"]["economy"]
        self.assertEqual([e["stream_ms"] for e in economy["score_updates"]], [960000, 1860000])
        tempo = economy["all"]["tempo"]
        self.assertEqual([p["has_marker"] for p in tempo["periods"]], [True, True, False])
        self.assertEqual([p["points"] for p in tempo["periods"]], [41365, 30030, 555])
        self.assertEqual([p["window_points"] for p in tempo["periods"]], [4710, 3905, 555])
        # Including verified Missile spawns adds 530 and 225 points to the RPC-only baseline.
        self.assertEqual([p["active_points"] for p in tempo["periods"]], [1030, 1175, 0])
        self.assertEqual(economy["all"]["supply"]["from_allies_kg"], 7892)
        for player in detail["players"]:
            view = economy["players"][str(player["player_id"])]
            self.assertEqual(sum(view["tempo"]["points_by_bin"]), player["total_spawned_unit_score"])
            self.assertEqual(sum(view["supply"]["groups_kg"].values()), player["supply_used"])
            self.assertEqual(view["supply"]["difference_kg"], 0)
        for team in (0, 1):
            flows = [economy["players"][str(p["player_id"])]["supply"]
                     for p in detail["players"] if p["team_id"] == team]
            self.assertEqual(sum(f["from_allies_kg"] for f in flows), sum(f["by_allies_kg"] for f in flows))

    def test_unit_sites_by_kind_and_team(self) -> None:
        url = "/api/matches/10348003/hotspots"
        for kind, expected in [("sam", 9), ("artillery", 33), ("atgm", 27), ("recon", 9)]:
            response = self.client.get(url, params={"kind": kind})
            self.assertEqual(response.status_code, 200, response.text)
            grid = response.json()
            observed = [s for c in grid["cells"] for s in c["evidence"] if s["fight_id"] == 10348003]
            self.assertEqual(len({s["net_id"] for s in observed}), expected)
            self.assertEqual(len(observed), expected)
            self.assertTrue(all(s["map_z"] < 0 and s["kind"] == kind for s in observed))
            if kind == "sam":
                self.assertTrue(all(s["source"] == "missile" for s in observed))
            if kind == "recon":
                self.assertTrue(all(s["hold_s"] >= 60 for s in observed))
            for cell in grid["cells"]:
                self.assertEqual(cell["survived"] + cell["killed"] + cell["refunded"], cell["site_count"])
        alpha = self.client.get(url, params={"kind": "sam", "team": 0}).json()
        self.assertTrue(all(s["team_id"] == 0 for c in alpha["cells"] for s in c["evidence"]))
        self.assertEqual(self.client.get(url, params={"kind": "other"}).status_code, 422)
        self.assertEqual(self.client.get(url, params={"kind": "atgm", "team": 3}).status_code, 422)
        self.assertEqual(self.client.get("/api/matches/999999999/hotspots?kind=sam").status_code, 404)

    def test_hotspot_combined_filters_and_invalid_ranges(self) -> None:
        url = "/api/matches/10348003/hotspots"
        for kind, count in [("artillery", 13), ("supply", 9), ("recon", 2), ("sam", 4), ("atgm", 8)]:
            response = self.client.get(url, params={"kind": kind, "phase": 2, "control": "leading",
                                                    "elo_min": 1000, "elo_max": 1500})
            self.assertEqual(response.status_code, 200, response.text)
            grid = response.json()
            evidence = [s for c in grid["cells"] for s in c["evidence"] if s["fight_id"] == 10348003]
            self.assertEqual(len(evidence), count)
            self.assertTrue(all(900.001 <= s["battle_s"] < 1800.001 and 1000 <= s["elo_before"] < 1500
                                and s["objectives"][s["team_id"]] > s["objectives"][1 - s["team_id"]]
                                and "observations" not in s for s in evidence))
        for query in ["phase=4", "phase=-1", "control=none", "elo_min=nan", "elo_max=inf",
                      "elo_min=-1", "elo_min=10&elo_max=10", "elo_min=50&elo_unknown=true"]:
            self.assertEqual(self.client.get(f"{url}?kind=atgm&{query}").status_code, 422, query)

    def test_sightline_candidates_and_history(self) -> None:
        url = "/api/matches/10348003/sightlines"
        params = {"x": 4066, "z": -1676, "team": 0, "phase": 2, "control": "trailing"}
        response = self.client.get(url, params=params)
        self.assertEqual(response.status_code, 200, response.text[:100])
        result = response.json()
        self.assertTrue(result["candidates"])
        for row in result["candidates"]:
            self.assertEqual((row["team_id"], row["phase"], row["control"]), (1, 2, "trailing"))
            self.assertIn(row["los"]["status"], ("clear", "unknown"))
            self.assertNotIn("observations", row)
            for gun in row["guns"]:
                self.assertEqual(gun["team_id"], 0)
                distance = math.hypot(row["x"] - gun["x"], row["map_z"] - gun["map_z"])
                self.assertAlmostEqual(gun["distance_m"], distance)
                self.assertTrue(gun["min_m"] <= distance <= gun["max_m"])
                self.assertAlmostEqual(gun["flight_s"], distance / gun["speed_m_s"])
        recon = next(c for c in result["candidates"] if c["net_id"] == 277261 and c["fight_id"] == 10348003
                     and c["battle_s"] == 1121.101)
        self.assertTrue(recon["guns"])
        self.assertAlmostEqual(recon["distance_m"], 50.119, places=3)
        for bad in [{"team": 2}, {"x": "nan"}, {"z": "inf"}, {"z": 100}, {"phase": 4}]:
            self.assertEqual(self.client.get(url, params={**params, **bad}).status_code, 422)
        self.assertEqual(self.client.get(url.replace("10348003", "999999999"), params=params).status_code, 404)

    def test_supply_audit_and_local_hotspots(self) -> None:
        response = self.client.get("/api/matches/10348003/supplies")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        audit, grid = data["audit"], data["hotspots"]
        self.assertEqual(audit["site_count"], 37)
        self.assertEqual(audit["outcomes"], {"exploded": 9, "other": 13, "open": 15, "unknown": 0})
        self.assertAlmostEqual(audit["known_stock_kg"], 36662.8773, places=3)
        self.assertEqual(audit["nearby_victim_count"], 6)
        first = audit["events"][0]
        self.assertEqual(first["net_id"], 277007)
        self.assertAlmostEqual(first["battle_s"], 647.301)
        self.assertAlmostEqual(first["stock_age_s"], 2.3)
        self.assertEqual(first["nearby_deaths"][0]["victim_net_id"], 276897)
        self.assertEqual(first["nearby_deaths"][0]["hp_drops"], [
            {"event_idx": 1975, "amount": 1, "delta_ms": 0},
        ])
        self.assertLess(first["map_z"], 0)
        self.assertEqual(sum(c["site_count"] for c in grid["cells"]), grid["site_count"])
        self.assertGreaterEqual(grid["site_count"], 37)
        self.assertIn(10348003, {f for c in grid["cells"] for f in c["fight_ids"]})
        self.assertEqual(self.client.get("/api/matches/999999999/supplies").status_code, 404)

    def test_sector_signals_link_to_engagement_and_zone(self) -> None:
        url = "/api/matches/10348003/sector-signals"
        result = self.client.get(url).json()
        self.assertEqual(result["engagement_count"], 482)
        self.assertEqual(len(result["signals"]), 16)
        self.assertTrue(any(signal["engagement_id"] == "eng-0248" and signal["uid"] == 101
                            and signal["status"] == "holding" for signal in result["signals"]))
        self.assertEqual(self.client.get(url.replace("10348003", "999999999")).status_code, 404)

    def test_sector_density_and_scoot_evidence(self) -> None:
        url = "/api/matches/10348003"
        report = self.client.get(url).json()["analysis"]["diagnostics"]["scoot"]
        summary = report["all"]
        self.assertEqual((summary["salvos"], summary["rounds"], summary["units"]), (130, 810, 33))
        self.assertEqual((summary["timely"], summary["late"], summary["unknown"]), (48, 75, 7))
        self.assertAlmostEqual(summary["score"], 4800 / 123)
        self.assertAlmostEqual(summary["stationary_counter_rate"], 1 / 75)
        self.assertEqual(sum(r["salvos"] for r in report["players"].values()), 130)
        loss, = [r for r in report["salvos"] if r["stationary_counter"]]
        self.assertEqual((loss["net_id"], loss["killer_net_id"], loss["last_s"], loss["death_s"]),
                         (277216, 277420, 1012, 1251))
        detail = self.client.get(url + "/engagements/eng-0248").json()
        sectors = detail["force_density"]["sectors"]
        self.assertEqual(len(sectors), 9)
        self.assertAlmostEqual(sum(s["area_km2"] for s in sectors), 81)
        self.assertEqual(sectors[0]["uid"], detail["nearest_objective_uid"])
        self.assertEqual(sectors[0]["loss_points"], [660, 0])
        self.assertEqual(sectors[0]["assessment"]["status"], "holding")
        self.assertEqual([[t["known_cost_points"] for t in s["teams"]] for s in sectors[0]["snapshots"]],
                         [[2880, 1475], [3025, 1815], [2365, 1815]])
        for index in range(3):
            ids = [n for s in sectors for t in s["snapshots"][index]["teams"] for n in t["unit_net_ids"]]
            self.assertEqual(len(ids), len(set(ids)))

    def test_engagement_density_matches_ground_positions_and_replay_costs(self) -> None:
        match_url = "/api/matches/10348003"
        leading = self.client.get(f"{match_url}/engagements").json()[0]
        response = self.client.get(f"{match_url}/engagements/{leading['engagement_id']}")
        self.assertEqual(response.status_code, 200, response.text)
        detail = response.json()
        self.assertTrue(detail["events"])
        density = detail["force_density"]
        self.assertEqual(density["status"], "estimated")
        self.assertAlmostEqual(density["area_km2"], math.pi * (density["radius_m"] / 1000) ** 2)
        snapshots = density["snapshots"]
        self.assertEqual([row["phase"] for row in snapshots], ["before", "during", "end"])
        self.assertAlmostEqual(snapshots[0]["battle_s"], leading["start_s"] - 15)
        self.assertAlmostEqual(snapshots[1]["battle_s"], (leading["start_s"] + leading["end_s"]) / 2)
        self.assertEqual(snapshots[2]["battle_s"], leading["end_s"])

        units = {unit["net_id"]: unit for unit in self.client.get(f"{match_url}/units").json()}
        sampled = self.client.get(f"{match_url}/positions", params={"t": snapshots[1]["battle_s"]}).json()["positions"]
        for team in snapshots[1]["teams"]:
            ground = [row["net_id"] for row in sampled
                      if row["team_id"] == team["team_id"] and row["type"] in {"Vehicle", "Infantry"}
                      and math.hypot(row["map_x"] - detail["center_x"], row["map_z"] - detail["center_z"])
                      <= density["radius_m"]]
            known_cost = sum(units[net_id]["base_cost"] for net_id in ground if net_id in units)
            self.assertEqual(set(team["unit_net_ids"]), set(ground))
            self.assertEqual(team["known_cost_points"], known_cost)
            self.assertAlmostEqual(team["density_points_per_km2"], known_cost / density["area_km2"])


if __name__ == "__main__":
    unittest.main()
