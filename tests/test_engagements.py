from __future__ import annotations

import math
import unittest
from dataclasses import replace
from time import perf_counter

from ba_analyzer.analytics.engagements import (
    EngagementConfig,
    EngagementEvent,
    cluster_engagements,
    detect_engagements,
)


def ev(
    event_id: str,
    t: int,
    x: float | None,
    z: float | None,
    *,
    actor: int | None = 1,
    team: str | int | None = "A",
    cost: float = 0.0,
    victim: int | None = None,
    victim_team: str | int | None = None,
    victim_cost: float = 0.0,
    kind: str = "shot",
    supply: float = 0.0,
) -> EngagementEvent:
    return EngagementEvent(
        event_id=event_id,
        stream_time_ms=t,
        actor_net_id=actor,
        x=x,
        z=z,
        actor_team=team,
        actor_cost=cost,
        victim_net_id=victim,
        victim_team=victim_team,
        victim_cost=victim_cost,
        event_type=kind,
        supply_cost=supply,
    )


def signature(result):
    return [
        (
            item.start_stream_ms,
            item.end_stream_ms,
            round(item.center_x, 6),
            round(item.center_z, 6),
            item.event_ids,
        )
        for item in result.engagements
    ]


class EngagementClusteringTests(unittest.TestCase):
    def test_two_spatially_separated_engagements(self) -> None:
        events = [
            ev("a1", 0, 0, 0),
            ev("a2", 1000, 20, 0),
            ev("b1", 100, 1000, 1000),
            ev("b2", 1200, 1020, 1000),
        ]
        result = detect_engagements(events)
        self.assertEqual(len(result.engagements), 2)
        self.assertEqual(result.engagements[0].event_ids, ("a1", "a2"))
        self.assertEqual(result.engagements[1].event_ids, ("b1", "b2"))
        self.assertAlmostEqual(result.engagements[0].center_x, 10.0)
        self.assertAlmostEqual(result.engagements[1].center_z, 1000.0)
        self.assertEqual(result.unlocated_events, ())

    def test_time_gap_splits_same_location(self) -> None:
        events = [
            ev("a1", 0, 100, 100),
            ev("a2", 1000, 105, 100),
            ev("b1", 20000, 100, 100),
            ev("b2", 21000, 105, 100),
        ]
        result = detect_engagements(events, EngagementConfig(time_gap_ms=5000))
        self.assertEqual(len(result.engagements), 2)
        self.assertEqual(result.engagements[0].event_ids, ("a1", "a2"))
        self.assertEqual(result.engagements[1].event_ids, ("b1", "b2"))

    def test_max_duration_splits_sustained_fight_and_sparse_chain(self) -> None:
        events = [ev(f"e{i:03d}", i * 1000, 50, 50) for i in range(31)]
        config = EngagementConfig(time_gap_ms=3000, max_duration_ms=10000, min_events=1)
        result = detect_engagements(events, config)
        self.assertEqual(len(result.engagements), 3)
        self.assertEqual(
            [(e.start_stream_ms, e.end_stream_ms) for e in result.engagements],
            [(0, 10000), (11000, 21000), (22000, 30000)],
        )
        self.assertTrue(all(e.duration_ms <= 10000 for e in result.engagements))

        # Sparse but continuous firing (interval < time_gap) over ten minutes must
        # not become one giant engagement.
        sparse = [ev(f"s{i:03d}", i * 4000, 0, 0) for i in range(151)]
        sparse_result = detect_engagements(
            sparse,
            EngagementConfig(time_gap_ms=5000, max_duration_ms=45000, min_events=1),
        )
        self.assertGreater(len(sparse_result.engagements), 5)
        self.assertTrue(
            all(e.duration_ms <= 45000 for e in sparse_result.engagements)
        )
        self.assertEqual(
            sum(e.event_count for e in sparse_result.engagements), len(sparse)
        )

    def test_out_of_order_input_is_deterministic(self) -> None:
        ordered = [
            ev("e1", 0, 0, 0),
            ev("e2", 2000, 5, 5),
            ev("e3", 20000, 500, 500),
            ev("e4", 21000, 510, 500),
        ]
        shuffled = [ordered[3], ordered[1], ordered[0], ordered[2]]
        baseline = detect_engagements(ordered, EngagementConfig(time_gap_ms=5000))
        result = detect_engagements(shuffled, EngagementConfig(time_gap_ms=5000))
        self.assertEqual(signature(result), signature(baseline))
        self.assertEqual(result.engagements[0].events, baseline.engagements[0].events)

    def test_duplicate_event_ids_are_deduplicated_and_reported(self) -> None:
        events = [
            ev("same", 0, 10, 10),
            ev("same", 100000, 900, 900),  # duplicate id, later fact is discarded
            ev("other", 500, 12, 10),
            ev("same", 0, 10, 10),
        ]
        result = detect_engagements(events, EngagementConfig(min_events=1))
        self.assertEqual(result.input_event_count, 4)
        self.assertEqual(result.duplicate_event_count, 2)
        self.assertEqual(result.duplicate_event_ids, ("same",))
        self.assertEqual(len(result.engagements), 1)
        self.assertEqual(result.engagements[0].event_ids, ("same", "other"))
        self.assertEqual(result.engagements[0].start_stream_ms, 0)

    def test_missing_and_non_finite_coordinates_are_not_placed_at_origin(self) -> None:
        events = [
            ev("missing", 100, None, 0),
            ev("missing_z", 110, 10, None),
            ev("nan", 120, float("nan"), 10),
            ev("inf", 130, 10, float("inf")),
            ev("valid1", 1000, 500, 500),
            ev("valid2", 1500, 510, 500),
        ]
        result = detect_engagements(events)
        self.assertEqual(len(result.engagements), 1)
        self.assertEqual(result.engagements[0].event_ids, ("valid1", "valid2"))
        self.assertAlmostEqual(result.engagements[0].center_x, 505.0)
        self.assertEqual(
            [(item.event_id, item.reason) for item in result.unlocated_events],
            [
                ("missing", "missing_coordinates"),
                ("missing_z", "missing_coordinates"),
                ("nan", "non_finite_coordinates"),
                ("inf", "non_finite_coordinates"),
            ],
        )
        all_kept_ids = {eid for e in result.engagements for eid in e.event_ids}
        self.assertTrue(all(not eid.startswith("missing") for eid in all_kept_ids))

    def test_min_events_filter_keeps_diagnostic_and_single_death_handling(self) -> None:
        events = [
            ev("solo", 0, 1000, 1000),
            ev("a1", 1000, 0, 0),
            ev("a2", 1500, 10, 0),
        ]
        default_result = detect_engagements(events)
        self.assertEqual(len(default_result.engagements), 1)
        self.assertEqual(len(default_result.discarded_clusters), 1)
        discarded = default_result.discarded_clusters[0]
        self.assertEqual(discarded.event_ids, ("solo",))
        self.assertEqual(discarded.reason, "below_min_events")

        one = detect_engagements(events, EngagementConfig(min_events=1))
        self.assertEqual(len(one.engagements), 2)

        lone_death = [
            ev(
                "death1",
                1000,
                42,
                84,
                actor=10,
                team="A",
                cost=100,
                victim=20,
                victim_team="B",
                victim_cost=250,
                kind="KILL",
            )
        ]
        default_death = detect_engagements(lone_death)
        self.assertEqual(default_death.engagements, ())
        kept_death = detect_engagements(lone_death, EngagementConfig(min_events=1))
        self.assertEqual(len(kept_death.engagements), 1)
        engagement = kept_death.engagements[0]
        self.assertEqual(engagement.event_counts, {"death": 1})
        self.assertEqual(engagement.lost_value, 250.0)
        self.assertEqual(engagement.committed_value, 350.0)
        self.assertEqual(engagement.team("B").lost_unit_net_ids, (20,))

    def test_cost_dedup_losses_supply_and_event_counts(self) -> None:
        events = [
            ev("s1", 0, 0, 0, actor=1, team="A", cost=100, kind="shot", supply=5),
            ev(
                "d1",
                1000,
                10,
                0,
                actor=1,
                team="A",
                cost=100,
                victim=2,
                victim_team="B",
                victim_cost=200,
                kind="damage",
            ),
            ev(
                "k1",
                2000,
                20,
                0,
                actor=1,
                team="A",
                cost=100,
                victim=2,
                victim_team="B",
                victim_cost=200,
                kind="death",
                supply=2,
            ),
            ev(
                "s2",
                1500,
                5,
                5,
                actor=3,
                team="A",
                cost=1500,
                kind="shot",
                supply=3,
            ),
            ev(
                "k2",
                3000,
                0,
                0,
                actor=3,
                team="A",
                cost=1500,
                victim=4,
                victim_team="B",
                victim_cost=300,
                kind="death",
                supply=7,
            ),
        ]
        result = detect_engagements(events)
        self.assertEqual(len(result.engagements), 1)
        engagement = result.engagements[0]
        self.assertEqual(engagement.event_count, 5)
        self.assertEqual(
            engagement.event_counts, {"damage": 1, "death": 2, "shot": 2}
        )
        self.assertEqual(engagement.supply_burned, 17.0)
        team_a = engagement.team("A")
        team_b = engagement.team("B")
        self.assertIsNotNone(team_a)
        self.assertIsNotNone(team_b)
        self.assertEqual(team_a.unit_net_ids, (1, 3))
        self.assertEqual(team_a.committed_value, 1600.0)
        self.assertEqual(team_a.lost_value, 0.0)
        self.assertEqual(team_a.supply_burned, 17.0)
        self.assertEqual(team_b.unit_net_ids, (2, 4))
        self.assertEqual(team_b.committed_value, 500.0)
        self.assertEqual(team_b.lost_unit_net_ids, (2, 4))
        self.assertEqual(team_b.lost_value, 500.0)
        self.assertEqual(engagement.committed_value, 2100.0)
        self.assertEqual(engagement.lost_value, 500.0)

    def test_death_without_victim_cost_falls_back_to_committed_cost(self) -> None:
        events = [
            ev(
                "hit",
                0,
                0,
                0,
                actor=1,
                team="A",
                cost=50,
                victim=2,
                victim_team="B",
                victim_cost=400,
                kind="damage",
            ),
            ev(
                "death",
                500,
                0,
                0,
                actor=1,
                team="A",
                cost=50,
                victim=2,
                victim_team="B",
                victim_cost=0,
                kind="death",
            ),
        ]
        engagement = detect_engagements(events).engagements[0]
        self.assertEqual(engagement.team("B").committed_value, 400.0)
        self.assertEqual(engagement.team("B").lost_value, 400.0)

    def test_irrelevant_and_heartbeat_events_are_ignored_explicitly(self) -> None:
        events = [
            ev("h1", 0, 0, 0, kind="heartbeat"),
            ev("h2", 1000, 0, 0, kind="position"),
            ev("s1", 0, 0, 0, kind="shot"),
            ev("s2", 1000, 10, 0, kind="shot"),
        ]
        result = detect_engagements(events)
        self.assertEqual(result.ignored_event_ids, ("h1", "h2"))
        self.assertEqual(
            result.ignored_event_type_counts, {"heartbeat": 1, "position": 1}
        )
        self.assertEqual(len(result.engagements), 1)
        self.assertEqual(result.engagements[0].event_ids, ("s1", "s2"))
        self.assertEqual(result.clustered_event_count, 2)

    def test_mapping_input_and_same_timestamp_multiple_fronts(self) -> None:
        rows = []
        for index in range(20):
            x = index * 1000.0
            rows.append(
                {
                    "event_id": f"f{index}-a",
                    "stream_time_ms": 5000,
                    "x": x,
                    "z": 0.0,
                    "actor_net_id": 100 + index,
                    "team": 0 if index % 2 == 0 else 1,
                    "cost": 100,
                    "event_type": "shot",
                }
            )
            rows.append(
                {
                    "event_id": f"f{index}-b",
                    "stream_time_ms": 5000,
                    "x": x + 5,
                    "z": 0.0,
                    "actor_net_id": 200 + index,
                    "team": 1 if index % 2 == 0 else 0,
                    "cost": 100,
                    "event_type": "damage",
                }
            )
        result = detect_engagements(rows)
        self.assertEqual(len(result.engagements), 20)
        self.assertTrue(all(e.duration_ms == 0 for e in result.engagements))

    def test_config_validation_and_boundaries(self) -> None:
        with self.assertRaises(ValueError):
            EngagementConfig(time_gap_ms=-1)
        with self.assertRaises(ValueError):
            EngagementConfig(spatial_radius=0)
        with self.assertRaises(ValueError):
            EngagementConfig(spatial_radius=float("inf"))
        with self.assertRaises(ValueError):
            EngagementConfig(min_events=0)
        with self.assertRaises(ValueError):
            EngagementConfig(max_duration_ms=-1)
        with self.assertRaises(ValueError):
            EngagementConfig(max_events_per_engagement=0)

        # Exact boundary values are inclusive.
        same_gap = [
            ev("g1", 0, 0, 0),
            ev("g2", 1000, 0, 0),
        ]
        self.assertEqual(
            len(detect_engagements(same_gap, EngagementConfig(time_gap_ms=1000, min_events=1)).engagements),
            1,
        )
        self.assertEqual(
            len(detect_engagements(same_gap, EngagementConfig(time_gap_ms=999, min_events=1)).engagements),
            2,
        )

        same_radius = [ev("r1", 0, 0, 0), ev("r2", 0, 100, 0)]
        self.assertEqual(
            len(detect_engagements(same_radius, EngagementConfig(spatial_radius=100, min_events=1)).engagements),
            1,
        )
        self.assertEqual(
            len(detect_engagements(same_radius, EngagementConfig(spatial_radius=99.9, min_events=1)).engagements),
            2,
        )

        same_duration = [ev("t1", 0, 0, 0), ev("t2", 10000, 0, 0)]
        self.assertEqual(
            len(
                detect_engagements(
                    same_duration,
                    EngagementConfig(time_gap_ms=20000, max_duration_ms=10000, min_events=1),
                ).engagements
            ),
            1,
        )
        self.assertEqual(
            len(
                detect_engagements(
                    same_duration,
                    EngagementConfig(time_gap_ms=20000, max_duration_ms=9999, min_events=1),
                ).engagements
            ),
            2,
        )

        capped = [ev(f"c{i}", i * 100, 0, 0) for i in range(5)]
        capped_result = detect_engagements(
            capped,
            EngagementConfig(
                time_gap_ms=1000,
                max_duration_ms=10000,
                min_events=1,
                max_events_per_engagement=2,
            ),
        )
        self.assertEqual(
            [e.event_count for e in capped_result.engagements], [2, 2, 1]
        )

        aliases = [
            ev("a1", 0, 0, 0, kind="fire"),
            ev("a2", 100, 0, 0, kind="hit"),
            ev("a3", 200, 0, 0, kind="killed"),
        ]
        alias_result = detect_engagements(aliases)
        self.assertEqual(
            alias_result.engagements[0].event_counts,
            {"damage": 1, "death": 1, "shot": 1},
        )
        self.assertIs(cluster_engagements, detect_engagements)

        # Custom relevant types are canonicalized as well.
        custom = detect_engagements(
            [ev("x1", 0, 0, 0, kind="heartbeat"), ev("x2", 10, 0, 0, kind="heartbeat")],
            EngagementConfig(relevant_event_types=frozenset({"heartbeat"})),
        )
        self.assertEqual(len(custom.engagements), 1)

    def test_frozen_event_is_accepted_directly(self) -> None:
        base = ev("m1", 0, 0, 0)
        event = replace(base, event_id="m2", stream_time_ms=100)
        result = detect_engagements([event, base])
        self.assertEqual(len(result.engagements), 1)
        self.assertEqual(result.engagements[0].event_ids, ("m1", "m2"))


class EngagementPerformanceTests(unittest.TestCase):
    @staticmethod
    def _make_events(count: int, step_ms: int = 100) -> list[EngagementEvent]:
        return [
            ev(
                f"p{i}",
                i * step_ms,
                (i % 5) * 2.0,
                0.0,
                actor=(i % 40) + 1,
                team=(i % 40) % 2,
                cost=100,
                kind=("shot", "damage", "death")[i % 3],
            )
            for i in range(count)
        ]

    def test_large_input_linearish_and_bounded(self) -> None:
        config = EngagementConfig(
            time_gap_ms=1000,
            spatial_radius=100.0,
            min_events=1,
            max_duration_ms=45_000,
        )

        def timed(count: int) -> tuple[float, int]:
            events = self._make_events(count)
            start = perf_counter()
            result = detect_engagements(events, config)
            elapsed = perf_counter() - start
            return elapsed, len(result.engagements)

        small_time, small_count = timed(4000)
        large_time, large_count = timed(16000)
        self.assertGreater(small_count, 0)
        self.assertGreater(large_count, 0)
        self.assertLess(large_time, 5.0)
        # Four times the input should not explode quadratically (16x); allow
        # generous slack for scheduler noise while still detecting O(n^2).
        self.assertLess(large_time / max(small_time, 1e-4), 8.0)

    def test_many_simultaneous_spatial_fronts_use_grid(self) -> None:
        events = []
        for front in range(100):
            x = front * 500.0
            for offset in range(5):
                events.append(
                    ev(
                        f"front-{front}-{offset}",
                        1000 + offset * 100,
                        x + offset,
                        0.0,
                        actor=front * 10 + offset,
                        team=front % 2,
                        cost=100,
                    )
                )
        result = detect_engagements(events, EngagementConfig(spatial_radius=50.0))
        self.assertEqual(len(result.engagements), 100)
        self.assertTrue(all(e.event_count == 5 for e in result.engagements))


if __name__ == "__main__":
    unittest.main()
