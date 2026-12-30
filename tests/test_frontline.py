from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ba_analyzer.analytics.frontline import FrontlineConfig, analyze_frontline
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import UnitDeathRecord, parse_match
from ba_analyzer.parser.semantic import DamageRecord, EntityTimeline, PositionSample, SemanticParseResult, ShotRecord
from ba_analyzer.terrain.loader import TerrainGrid, TerrainModel, load_sandbox_terrain
from ba_analyzer.terrain.los import estimate_los
from tests.helpers import write_replay


try:
    import numpy as np
except ImportError:
    np = None


def _terrain() -> TerrainModel:
    ground = TerrainGrid(np.zeros((100, 100)), 0, -1000, 10.0)
    cover = TerrainGrid(np.zeros((100, 100), dtype=np.uint8), 0, -1000, 10.0)
    structures = TerrainGrid(np.zeros((100, 100)), 0, -1000, 10.0)
    return TerrainModel(ground, cover, structures)


def _scenario(tmp_path):
    base = parse_match(load_replay(write_replay(tmp_path / "record.replay.zip")))
    units = {unit.net_id: unit for unit in base.units}
    tank, enemy = units[10], units[11]
    players = (*base.players, replace(base.players[0], player_id=3, name="Teammate"))
    match = replace(
        base,
        players=players,
        duration_s=55,
        units=(
            replace(tank, spawn_time_unix=1000, death_time_unix=1022, option_ids=()),
            replace(enemy, spawn_time_unix=1000, option_ids=()),
            replace(tank, net_id=12, owner_player_id=3, unit_type_id=12, spawn_time_unix=1000, death_time_unix=1008, option_ids=()),
            replace(tank, net_id=13, owner_player_id=3, unit_type_id=13, spawn_time_unix=1000, death_time_unix=None, option_ids=()),
            replace(tank, net_id=14, owner_player_id=3, unit_type_id=12, spawn_time_unix=1035, death_time_unix=None, option_ids=()),
        ),
        unit_deaths=(UnitDeathRecord(1022, 11, 10),),
    )
    catalog = StaticCatalog()
    catalog.units = {
        501: {"name": "Heavy tank", "type": "Vehicle", "cat": "Combat", "role": "Main Battle Tank"},
        177: {"name": "Aircraft", "type": "Plane", "cat": "Air", "role": "CAS Aircraft"},
        12: {"name": "AA", "type": "Vehicle", "cat": "Support", "role": "SHORAD AA", "weapons": [{"r": [0, 400, 600]}]},
        13: {"name": "IFV teammate", "type": "Vehicle", "cat": "Combat", "role": "IFV"},
        15: {"name": "Scouts", "type": "Infantry", "cat": "Recon", "role": "Recon Infantry", "vision": [400, 500, 600]},
    }
    positions = {
        10: (500, 500),
        11: (800, 480),
        12: (510, 505),
        13: (530, 520),
        14: (510, 505),
    }
    entities = {}
    for unit in match.units:
        x, z = positions[unit.net_id]
        start = (unit.spawn_time_unix - 1000) * 1000
        end = (unit.death_time_unix - 1000 + 30) * 1000 if unit.death_time_unix else None
        entities[unit.net_id] = EntityTimeline(
            unit.net_id, "Unit", unit.owner_player_id, unit.unit_type_id, start, end,
            positions=[PositionSample(time, x, 40 if unit.net_id == 11 else 0, z) for time in range(start, 55_001, 1000)],
        )
    semantic = SemanticParseResult(entities, [], {}, {}, [], 0, set(), 0, 0)
    clock = ClockCalibration(0, (), 55_000, 1000, 55.0)
    map_info = {"objectives": [{"uid": 1, "name": "Alpha", "outline": [[480, -520], [520, -520], [520, -480], [480, -480]]}]}
    return match, semantic, catalog, clock, map_info


@unittest.skipIf(np is None, "terrain analytics require NumPy")
class FrontlineTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

    def test_ray_tracks_ridge_structures_and_canopy(self):
        terrain = _terrain()
        start, end = (250, -900), (250, -700)
        ray = estimate_los(terrain, start, end, observer_height_m=2, target_height_m=2)
        assert ray.status == "clear"
        assert ray.forest_m == 0

        terrain.landcover.data[15:28, :] = 2
        ray = estimate_los(terrain, start, end, observer_height_m=2, target_height_m=2)
        assert ray.status == "clear"
        self.assertAlmostEqual(ray.forest_m, 130, delta=3)
        assert ray.effective_distance_m > 270

        terrain.structures.data[20, :] = 12
        ray = estimate_los(terrain, start, end, observer_height_m=2, target_height_m=2)
        assert ray.blocker == "structure"
        self.assertAlmostEqual(ray.blocked_at_m, 100, delta=4)
        assert estimate_los(terrain, start, end, observer_height_m=35, target_height_m=35).status == "clear"

        terrain.ground.data[15, :] = 12
        assert estimate_los(terrain, start, end, observer_height_m=2, target_height_m=2).blocker == "terrain"
        assert estimate_los(None, start, end, observer_height_m=2, target_height_m=2).status == "unknown"
        assert estimate_los(terrain, start, (250, 1), observer_height_m=2, target_height_m=2).reason == "outside_terrain"


    def test_sandbox_png_origin_and_obstruction_channels(self):
        tmp_path = Path(self.tempdir.name)
        import json

        try:
            from PIL import Image as image
        except ImportError:
            self.skipTest("PNG decoding requires Pillow")
        metadata = {
            "size": [6, 6],
            "height": {"w": 2, "h": 2, "px": 3, "base": -10},
            "landcover": {"w": 2, "h": 2, "px": 3},
            "caps": [{"label": "Alpha", "c": [1.5, 4.5]}],
        }
        (tmp_path / "map.json").write_text(json.dumps(metadata))
        height = np.array([[[4, 176, 40, 255]] * 2, [[8, 152, 0, 255]] * 2], dtype=np.uint8)
        image.fromarray(height).save(tmp_path / "height.png")
        image.fromarray(np.array([[2, 3], [0, 4]], dtype=np.uint8)).save(tmp_path / "landcover.png")
        terrain = load_sandbox_terrain(tmp_path)

        assert terrain.height_at(1.5, -4.5) == 2
        assert terrain.height_at(1.5, -1.5) == 12
        assert terrain.height_at(1.5, -8) is None
        assert terrain.structures.sample(1.5, -4.5, interpolate=False) == 10
        assert terrain.landcover.sample(1.5, -4.5, interpolate=False) == 2
        assert terrain.nearest_road(4, -4, 2) == (4.5, -4.5)
        assert terrain.objectives == (("Alpha", 1.5, -1.5),)
        assert set(terrain.diagnostics()["asset_fingerprints"]) == {"height.png", "landcover.png", "map.json"}


    def test_combined_arms_uses_team_and_elimination_time_before_corpse_removal(self):
        tmp_path = Path(self.tempdir.name)
        match, semantic, catalog, clock, map_info = _scenario(tmp_path)
        friend, opponent = ((15, 3), (16, 2))
        for net_id, player_id in (friend, opponent):
            semantic.entities[net_id] = EntityTimeline(
                net_id, "Unit", player_id, 15, 9000,
                positions=[PositionSample(time, 510, 0, 520) for time in range(9000, 55_001, 1000)],
            )
        result = analyze_frontline(match, semantic, catalog, clock, map_info=map_info, terrain=_terrain())

        # One team scout supplies both eligible roles. The enemy scout and eliminated AA supply neither.
        assert result.unit_flags[10] == "support_observed"
        assert not [alert for alert in result.alerts if alert.alert_type == "lone_tank_death"]
        del semantic.entities[15]
        result = analyze_frontline(match, semantic, catalog, clock, map_info=map_info, terrain=_terrain())
        alert = next(alert for alert in result.alerts if alert.alert_type == "lone_tank_death")
        assert result.unit_flags[10] == "lone_tank_death"
        assert (alert.player_id, alert.start_s, alert.end_s, alert.x, alert.z) == (1, 2.0, 22.0, 500, -500)
        assert alert.detail["missing_roles"] == ["recon", "shorad", "infantry"]
        assert alert.detail["trigger_event_ids"] == ["death:000000"]
        assert alert.detail["losses"][0]["timestamp_source"] == "model_death_clock"


    def test_coverage_tracks_gap_after_aa_death_and_recovery(self):
        tmp_path = Path(self.tempdir.name)
        match, semantic, catalog, clock, map_info = _scenario(tmp_path)
        result = analyze_frontline(
            match, semantic, catalog, clock,
            map_info=map_info, terrain=_terrain(),
            config=FrontlineConfig(coverage_sample_step_s=2, min_gap_s=8),
        )
        alert = next(alert for alert in result.alerts if alert.alert_type == "aa_gap_breach")
        assert alert.detail["coverage_profile"] == "aa_high"
        assert alert.detail["team_id"] == 0
        assert alert.start_s == 8
        assert alert.end_s == 34
        assert alert.detail["previous_sample"]["status"] == "estimated_covered"
        assert alert.detail["recovery_sample"]["status"] == "estimated_covered"
        assert alert.detail["provider_removals"] == [{
            "net_id": 12, "unit_name": "AA", "stream_time_ms": 8000,
            "battle_s": 8.0, "source": "model_death_clock",
        }]
        assert alert.detail["losses"][0]["event_id"] == "death:000000"
        assert alert.detail["losses"][0]["attacker_net_id"] == 11
        assert alert.detail["losses"][0]["battle_s"] == 22
        simultaneous = [
            item for item in result.alerts if item.detail.get("coverage_profile") == "aa_low"
            and item.detail["team_id"] == 0 and item.start_s == 8
        ]
        assert simultaneous and not simultaneous[0].detail["losses"]


    def test_missing_terrain_preserves_unknown_coverage_with_in_range_specialist(self):
        tmp_path = Path(self.tempdir.name)
        match, semantic, catalog, clock, map_info = _scenario(tmp_path)
        result = analyze_frontline(
            match, semantic, catalog, clock,
            map_info=map_info, config=FrontlineConfig(coverage_sample_step_s=2, min_gap_s=8),
        )
        assert result.diagnostics["terrain"]["status"] == "unavailable"
        assert result.diagnostics["coverage_sample_states"]["aa_high"]["unknown"] > 0
        assert "estimated_covered" not in result.diagnostics["coverage_sample_states"]["aa_high"]
        assert all(alert.detail["confidence"] == "low" for alert in result.alerts if alert.detail["kind"] == "model_estimate")

    def test_recon_gap_links_enemy_infiltration_damage_to_targeted_shot(self):
        tmp_path = Path(self.tempdir.name)
        match, semantic, catalog, clock, map_info = _scenario(tmp_path)
        aircraft = next(unit for unit in match.units if unit.net_id == 11)
        enemy_scout = replace(aircraft, net_id=16, unit_type_id=15)
        match = replace(match, units=(*match.units, enemy_scout))
        semantic.entities[16] = EntityTimeline(
            16, "Unit", 2, 15, 0,
            positions=[PositionSample(time, 520, 0, 475) for time in range(0, 55_001, 1000)],
        )
        semantic.shots.append(ShotRecord(23_800, 16, 54, 13, None))
        semantic.damages.append(DamageRecord(24_000, 13, 3.0, 10.0, 7.0))
        result = analyze_frontline(
            match, semantic, catalog, clock, map_info=map_info, terrain=_terrain(),
            config=FrontlineConfig(coverage_sample_step_s=2, min_gap_s=8),
        )
        window = next(
            alert for alert in result.alerts
            if alert.alert_type == "recon_blackout" and alert.detail["losses"]
        )
        self.assertEqual(window.detail["trigger_event_ids"], ["damage:000000", "shot:000000"])
        self.assertEqual(window.detail["losses"][0]["attacker_net_id"], 16)
        self.assertEqual(window.detail["losses"][0]["damage_hp"], 3.0)
        self.assertIsNone(window.detail["losses"][0]["loss_cost"])
        self.assertLess(window.detail["losses"][0]["attribution_confidence"], 1.0)


    def test_parented_or_stale_positions_do_not_count_as_world_support(self):
        tmp_path = Path(self.tempdir.name)
        match, semantic, catalog, clock, map_info = _scenario(tmp_path)
        semantic.entities[15] = EntityTimeline(
            15, "Unit", 3, 15, 9000, positions=[
                PositionSample(9000, 510, 0, 520),
                PositionSample(11_000, 0, 0, 0, parent_net_id=13),
                PositionSample(20_000, 5, 0, 5, parent_net_id=1000),
            ],
        )
        result = analyze_frontline(match, semantic, catalog, clock, map_info=map_info, terrain=_terrain())
        assert result.unit_flags[10] == "support_unknown"
        assert all(alert.alert_type != "lone_tank_death" for alert in result.alerts)
