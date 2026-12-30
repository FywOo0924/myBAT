from __future__ import annotations

import importlib.util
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


if __name__ == "__main__":
    unittest.main()
