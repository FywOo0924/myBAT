from __future__ import annotations

import json
from pathlib import Path
import unittest

from ba_analyzer.analytics.combat import analyze_combat
from ba_analyzer.analytics.mobility import analyze_mobility, point_in_polygon
from ba_analyzer.analytics.opening import AirTax, analyze_opening
from ba_analyzer.analytics.roi import analyze_roi
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import calibrate_clock
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.parser.semantic import parse_semantic_stream
from ba_analyzer.parser.stream_parser import iter_session_records
from ba_analyzer.terrain.maps import MapLibrary
from ba_analyzer.terrain.navigation_assets import NavigationLibrary
from ba_analyzer.terrain.routing import Router, load_navigation


SAMPLE = Path("samples/fight_10348003.replay.zip")


class GeometryTests(unittest.TestCase):
    def test_objective_polygon_membership(self) -> None:
        square = [[0, 0], [10, 0], [10, 10], [0, 10]]
        self.assertTrue(point_in_polygon(5, 5, square))
        self.assertFalse(point_in_polygon(15, 5, square))
        self.assertFalse(point_in_polygon(-1, 5, square))


class AirTaxTests(unittest.TestCase):
    def test_transport_survival_is_explicitly_limited(self) -> None:
        tax = AirTax(transport_helicopter_sorties=4, transport_helicopter_losses=1)
        self.assertEqual(tax.transport_survival_rate, 0.75)
        self.assertIn("not proof", tax.as_dict()["interpretation"])
        self.assertIsNone(AirTax().transport_survival_rate)


@unittest.skipUnless(SAMPLE.is_file(), "real replay sample is not available")
class V01BRealAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        bundle = load_replay(SAMPLE)
        cls.match = parse_match(bundle)
        data = bundle.read_stream()
        cls.semantic = parse_semantic_stream(data, match=cls.match)
        cls.clock = calibrate_clock(
            iter_session_records(data),
            fight_start_unix=cls.match.start_time_unix,
            declared_duration_s=cls.match.duration_s,
        )
        try:
            cls.catalog = StaticCatalog().load()
            cls.map_info = MapLibrary().get(cls.match.map_scene).info
        except FileNotFoundError as exc:
            raise unittest.SkipTest("Run the assets command to cache the real replay map and unit tables") from exc
        cls.opening = analyze_opening(cls.match, cls.semantic, cls.catalog, cls.clock)
        cls.roi = analyze_roi(cls.match, cls.semantic, cls.catalog)
        cls.combat = analyze_combat(cls.match, cls.semantic, cls.clock, map_info=cls.map_info)
        cls.mobility = analyze_mobility(cls.match, cls.semantic, cls.catalog, cls.clock, cls.map_info)

    def test_opening_build_order_links_and_air_exchange(self) -> None:
        self.assertEqual(self.opening.ghost_count, 82)
        self.assertEqual(self.opening.linked_ghost_count, 79)
        self.assertGreater(self.opening.link_rate, 0.96)
        purchases = [purchase for opening in self.opening.players.values() for purchase in opening.purchases]
        self.assertEqual(len({purchase.linked_unit_net_id for purchase in purchases if purchase.linked_unit_net_id}), 79)
        units = {unit.net_id: unit for unit in self.match.units}
        for purchase in purchases:
            if purchase.linked_unit_net_id is not None:
                self.assertEqual(purchase.cost, units[purchase.linked_unit_net_id].cost)
        self.assertEqual(self.opening.players[309501].air_tax.net_exchange, 595)
        self.assertEqual(self.opening.players[593698].air_tax.net_exchange, -295)
        json.dumps(self.opening.as_dict(), ensure_ascii=False)

    def test_combat_slices_and_supply_accounting(self) -> None:
        self.assertEqual(len(self.combat.engagements), 482)
        self.assertEqual(self.combat.diagnostics.input_event_count, 14848)
        self.assertEqual(self.combat.diagnostics.engagement_event_count, 14656)
        self.assertEqual(len(self.combat.diagnostics.unlocated_events), 0)
        self.assertTrue(all(item.nearest_objective for item in self.combat.engagements))
        self.assertEqual(sum(item.objective_flipped_to is not None for item in self.combat.engagements), 18)
        self.assertAlmostEqual(self.combat.supply_diagnostics.coverage, 54226.67150115967 / 132235.4008717537)
        self.assertAlmostEqual(
            sum(item.supply_burned_kg for item in self.combat.engagements),
            54226.67150115967,
            places=4,
        )
        for item in self.combat.engagements:
            self.assertAlmostEqual(item.supply_burned_kg, item.engagement.supply_burned)
            self.assertAlmostEqual(
                sum(team.supply_burned for team in item.engagement.teams),
                item.supply_burned_kg,
            )
            self.assertEqual(len(item.engagement.event_ids), item.engagement.event_count)
        json.dumps(self.combat.as_dict(self.clock), ensure_ascii=False)

    def test_first_entry_and_capture_timing(self) -> None:
        self.assertEqual(self.mobility.entry_count, 105)
        self.assertEqual(self.mobility.navigation_status, "straight_line_lower_bound_only")
        zone_c = next(zone for zone in self.mobility.objectives if zone.zone_uid == 103)
        self.assertAlmostEqual(zone_c.first_capture_s, 85.6)
        self.assertEqual(zone_c.first_entries[0].unit_name, "Milan")
        self.assertAlmostEqual(zone_c.first_entries[0].entry_s, 70.201)
        self.assertIsNotNone(zone_c.first_entries[0].straight_line_eta_s)
        self.assertIsNone(zone_c.first_entries[0].nav_eta_s)
        json.dumps(self.mobility.as_dict(), ensure_ascii=False)

    def test_native_navigation_computes_estimates_from_real_map(self) -> None:
        try:
            asset = NavigationLibrary().get(self.match.map_scene)
        except FileNotFoundError:
            self.skipTest("Run the assets command to cache native navigation")
        analysis = analyze_mobility(
            self.match, self.semantic, self.catalog, self.clock, self.map_info,
            router=Router(load_navigation(asset.graph_path)),
        )
        self.assertEqual(analysis.navigation_status, "native_graph_approximation")
        self.assertEqual(analysis.entry_count, self.mobility.entry_count)
        entries = [entry for objective in analysis.objectives for entry in objective.first_entries]
        routed = [entry for entry in entries if entry.nav_eta_s is not None]
        self.assertGreater(len(routed), 0)
        for entry in routed:
            self.assertGreaterEqual(entry.nav_eta_s, entry.spawn_s)
            self.assertAlmostEqual(entry.delay_vs_nav_s, entry.entry_s - entry.nav_eta_s)
        self.assertTrue(any(entry.baseline_note and "transport" in entry.baseline_note for entry in entries))

    def test_roi_attribution_and_no_kill_double_count(self) -> None:
        self.assertEqual(len(self.roi.attributions), 5094)
        self.assertAlmostEqual(self.roi.match_effective_damage_ratio, 0.7487253722929974)
        self.assertAlmostEqual(self.roi.match_value_per_hp, 4.76321419055275)
        self.assertGreater(self.roi.victims_over_cost_count, 0)
        self.assertGreater(self.roi.uncapped_effective_damage_value, self.roi.total_effective_damage_value)
        for unit in self.roi.units.values():
            self.assertAlmostEqual(
                unit.estimated_damage_value,
                unit.confidence_weighted_direct_value + unit.residual_estimated_value,
            )
            self.assertGreaterEqual(unit.attribution_coverage, 0)
            self.assertLessEqual(unit.attribution_coverage, 1)
            if unit.net_investment <= 0:
                self.assertIsNone(unit.estimated_economic_roi)
        self.assertTrue(any(unit.refund_value > 0 for unit in self.roi.units.values()))
        json.dumps(self.roi.as_dict(), ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
