from __future__ import annotations

import gzip
import math
from pathlib import Path
import struct
import tempfile
import unittest

from ba_analyzer.terrain.routing import (
    FIELD,
    FOREST,
    LAND,
    ROAD,
    Graph,
    NavigationData,
    NavigationFormatError,
    Router,
    RouteResult,
    decode_navigation,
    decode_navigation_gzip,
    load_navigation,
    nav_to_scene,
    scene_to_nav,
)


def pack_graph(step, coords, edges, heights=None):
    """Pack one BNG2 graph; edges are (source, target, mask, length)."""

    n = len(coords)
    if heights is None:
        heights = [0.0] * n
    adjacency = [[] for _ in range(n)]
    for source, target, mask, length in edges:
        adjacency[source].append((target, mask, length))
    degrees = [len(items) for items in adjacency]
    edge_count = sum(degrees)
    delta = []
    masks = []
    lengths = []
    for source, items in enumerate(adjacency):
        for target, mask, length in items:
            delta.append(target - source)
            masks.append(mask)
            lengths.append(length)
    header = struct.pack("<III", n, edge_count, int(step))
    arrays = [
        struct.pack(f"<{n}f", *(point[0] for point in coords)),
        struct.pack(f"<{n}f", *(point[1] for point in coords)),
        struct.pack(f"<{n}f", *heights),
        struct.pack(f"<{n}I", *degrees),
    ]
    if edge_count:
        arrays.extend([
            struct.pack(f"<{edge_count}i", *delta),
            struct.pack(f"<{edge_count}I", *masks),
            struct.pack(f"<{edge_count}f", *lengths),
        ])
    return header + b"".join(arrays)


def pack_navigation(main, roads, *, width=100, height=100, slug="test-map"):
    return (
        struct.pack("<4sII32s", b"BNG2", width, height, slug.encode("ascii"))
        + main
        + roads
    )


def make_simple_navigation():
    main = pack_graph(
        10,
        [(10.0, 10.0), (20.0, 10.0), (20.0, 20.0)],
        [
            (0, 1, ROAD, 10.0),
            (1, 0, ROAD, 10.0),
            (1, 2, FIELD, 10.0),
            (2, 1, FOREST, 10.0),
            (2, 0, ROAD | FIELD, 20.0),
        ],
        heights=[1.0, 2.0, 3.0],
    )
    roads = pack_graph(
        5,
        [(10.0, 10.0), (20.0, 10.0)],
        [(0, 1, ROAD, 10.0), (1, 0, ROAD, 10.0)],
        heights=[0.5, 0.5],
    )
    return pack_navigation(main, roads, width=100, height=100, slug="unit-test")


def make_road_field_navigation():
    main = pack_graph(
        10,
        [
            (10.0, 50.0),  # 0 start
            (10.0, 10.0),  # 1
            (90.0, 10.0),  # 2
            (50.0, 50.0),  # 3 field midpoint
            (90.0, 50.0),  # 4 goal
        ],
        [
            (0, 1, ROAD, 40.0),
            (1, 0, ROAD, 40.0),
            (1, 2, ROAD, 80.0),
            (2, 1, ROAD, 80.0),
            (2, 4, ROAD, 40.0),
            (4, 2, ROAD, 40.0),
            (0, 3, FIELD, 40.0),
            (3, 0, FIELD, 40.0),
            (3, 4, FIELD, 40.0),
            (4, 3, FIELD, 40.0),
        ],
    )
    roads = pack_graph(
        10,
        [(10.0, 50.0), (10.0, 10.0), (90.0, 10.0), (90.0, 50.0)],
        [
            (0, 1, ROAD, 40.0),
            (1, 0, ROAD, 40.0),
            (1, 2, ROAD, 80.0),
            (2, 1, ROAD, 80.0),
            (2, 3, ROAD, 40.0),
            (3, 2, ROAD, 40.0),
        ],
    )
    return pack_navigation(main, roads)


def make_forest_navigation():
    main = pack_graph(
        10,
        [
            (10.0, 50.0),  # 0 start
            (50.0, 50.0),  # 1 goal
            (50.0, 10.0),  # 2 field detour
        ],
        [
            (0, 1, FOREST, 40.0),
            (1, 0, FOREST, 40.0),
            (0, 2, FIELD, 40.0),
            (2, 0, FIELD, 40.0),
            (2, 1, FIELD, 40.0),
            (1, 2, FIELD, 40.0),
        ],
    )
    roads = pack_graph(
        10,
        [(10.0, 50.0), (50.0, 50.0)],
        [(0, 1, ROAD, 40.0), (1, 0, ROAD, 40.0)],
    )
    return pack_navigation(main, roads)


def make_navigation(main_graph):
    return decode_navigation(
        pack_navigation(
            main_graph,
            pack_graph(
                10,
                [(10.0, 10.0), (20.0, 10.0)],
                [(0, 1, ROAD, 10.0), (1, 0, ROAD, 10.0)],
            ),
        )
    )


class DecodeTests(unittest.TestCase):
    def test_decode_dual_graph_and_csr(self):
        navigation = decode_navigation(make_simple_navigation())
        self.assertIsInstance(navigation, NavigationData)
        self.assertEqual(navigation.map_width, 100.0)
        self.assertEqual(navigation.map_height, 100.0)
        self.assertEqual(navigation.slug, "unit-test")

        main = navigation.main
        self.assertIsInstance(main, Graph)
        self.assertEqual(main.n, 3)
        self.assertEqual(main.edges, 5)
        self.assertEqual(main.step, 10.0)
        self.assertEqual(main.x, (10.0, 20.0, 20.0))
        self.assertEqual(main.y, (10.0, 10.0, 20.0))
        self.assertEqual(main.height, (1.0, 2.0, 3.0))
        self.assertEqual(main.starts, (0, 1, 3, 5))
        self.assertEqual(main.targets, (1, 0, 2, 1, 0))
        self.assertEqual(main.mask, (ROAD, ROAD, FIELD, FOREST, ROAD | FIELD))
        self.assertEqual(main.length, (10.0, 10.0, 10.0, 10.0, 20.0))
        self.assertEqual(main.starts[-1], main.edges)

        roads = navigation.roads
        self.assertEqual(roads.n, 2)
        self.assertEqual(roads.edges, 2)
        self.assertEqual(roads.step, 5.0)
        self.assertEqual(roads.starts, (0, 1, 2))
        self.assertEqual(roads.targets, (1, 0))
        self.assertEqual(roads.mask, (ROAD, ROAD))

    def test_gzip_decode_and_file_roundtrip(self):
        raw = make_simple_navigation()
        compressed = gzip.compress(raw, mtime=0)
        from_memory = decode_navigation_gzip(compressed)
        self.assertEqual(from_memory.slug, "unit-test")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "navigation.bin"
            path.write_bytes(compressed)
            from_file = load_navigation(path)
        self.assertEqual(from_file.main.targets, from_memory.main.targets)
        self.assertEqual(from_file.roads.starts, from_memory.roads.starts)

    def test_bad_magic(self):
        payload = bytearray(make_simple_navigation())
        payload[0:4] = b"NOPE"
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(payload))

    def test_truncated_header_and_graph(self):
        raw = make_simple_navigation()
        with self.assertRaises(NavigationFormatError):
            decode_navigation(raw[:20])
        with self.assertRaises(NavigationFormatError):
            decode_navigation(raw[:-1])
        # Truncate the second (roads) graph header as well.
        with self.assertRaises(NavigationFormatError):
            decode_navigation(raw[:44 + len(pack_graph(10, [(0.0, 0.0)], [])) + 5])

    def test_trailing_bytes_rejected(self):
        with self.assertRaises(NavigationFormatError):
            decode_navigation(make_simple_navigation() + b"\x00")

    def test_bad_edge_target_and_csr_total(self):
        raw = bytearray(make_simple_navigation())
        # Header (44) + graph header (12) + x/y/height/degrees (3*16).
        delta_offset = 44 + 12 + 3 * 16
        struct.pack_into("<i", raw, delta_offset, 99)
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(raw))

        raw = bytearray(make_simple_navigation())
        # First node's degree becomes 0, leaving edges unconsumed.
        degrees_offset = 44 + 12 + 3 * 12
        struct.pack_into("<I", raw, degrees_offset, 0)
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(raw))

    def test_bad_edge_length_and_nonfinite_coordinate(self):
        raw = bytearray(make_simple_navigation())
        delta_offset = 44 + 12 + 3 * 16
        length_offset = delta_offset + 5 * 8
        struct.pack_into("<f", raw, length_offset, -1.0)
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(raw))

        raw = bytearray(make_simple_navigation())
        struct.pack_into("<f", raw, length_offset, float("nan"))
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(raw))

        raw = bytearray(make_simple_navigation())
        x_offset = 44 + 12
        struct.pack_into("<f", raw, x_offset, float("inf"))
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(raw))

    def test_bad_gzip_and_header_values(self):
        with self.assertRaises(NavigationFormatError):
            decode_navigation_gzip(b"not gzip data")

        raw = bytearray(make_simple_navigation())
        struct.pack_into("<I", raw, 4, 0)  # zero map width
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(raw))

        raw = bytearray(make_simple_navigation())
        struct.pack_into("<32s", raw, 12, b"bad\x00slug")
        with self.assertRaises(NavigationFormatError):
            decode_navigation(bytes(raw))


class CoordinateTests(unittest.TestCase):
    def test_scene_nav_roundtrip(self):
        map_height = 9000.0
        scene_x, scene_z = 5591.7, -380.8
        nav_x, nav_y = scene_to_nav(scene_x, scene_z, map_height)
        self.assertAlmostEqual(nav_x, 5591.7)
        self.assertAlmostEqual(nav_y, 8619.2)
        restored_x, restored_z = nav_to_scene(nav_x, nav_y, map_height)
        self.assertAlmostEqual(restored_x, scene_x)
        self.assertAlmostEqual(restored_z, scene_z)
        # Direct helper formula check, including a non-zero scene z.
        self.assertEqual(scene_to_nav(12.0, 34.0, 100.0), (12.0, 134.0))
        self.assertEqual(nav_to_scene(12.0, 134.0, 100.0), (12.0, 34.0))

    def test_invalid_coordinate_values(self):
        with self.assertRaises(ValueError):
            scene_to_nav(float("nan"), 0.0, 100.0)
        with self.assertRaises(ValueError):
            nav_to_scene(0.0, 0.0, float("inf"))


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.road_field = Router(decode_navigation(make_road_field_navigation()))

    def test_fast_route_prefers_road_over_field(self):
        result = self.road_field.route(
            (10.0, 50.0),
            (90.0, 50.0),
            mode="fast",
            road_kph=60.0,
            offroad_kph=20.0,
        )
        self.assertIsInstance(result, RouteResult)
        self.assertEqual(result.node_ids, (0, 1, 2, 4))
        self.assertAlmostEqual(result.weighted_distance, 160.0)
        self.assertAlmostEqual(result.total_distance, 160.0)
        self.assertAlmostEqual(result.road_distance, 160.0)
        self.assertAlmostEqual(result.offroad_distance, 0.0)
        self.assertAlmostEqual(result.forest_distance, 0.0)
        self.assertAlmostEqual(result.road_cost, 160.0)
        self.assertAlmostEqual(result.offroad_cost, 0.0)
        self.assertAlmostEqual(result.estimated_seconds, 160.0 / (60.0 / 3.6))
        self.assertEqual(result.source, "main")
        self.assertEqual(result.mode, "fast")
        self.assertIn("no_road_subgraph_splice", result.diagnostics)

    def test_normal_route_uses_unit_weights(self):
        result = self.road_field.route(
            (10.0, 50.0),
            (90.0, 50.0),
            mode="normal",
            road_kph=60.0,
            offroad_kph=20.0,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.node_ids, (0, 3, 4))
        self.assertAlmostEqual(result.weighted_distance, 80.0)
        self.assertAlmostEqual(result.total_distance, 80.0)
        self.assertAlmostEqual(result.offroad_distance, 80.0)
        self.assertAlmostEqual(result.road_distance, 0.0)
        self.assertAlmostEqual(result.estimated_seconds, 80.0 / (60.0 / 3.6))
        self.assertEqual(result.mode, "normal")

    def test_move_is_normal_alias(self):
        result = self.road_field.route(
            (10.0, 50.0), (90.0, 50.0), mode="move", road_kph=60.0, offroad_kph=20.0
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.mode, "normal")
        self.assertAlmostEqual(result.weighted_distance, 80.0)

    def test_forest_costs_three_times_field(self):
        router = Router(decode_navigation(make_forest_navigation()))
        fast = router.route(
            (10.0, 50.0),
            (50.0, 50.0),
            mode="fast",
            road_kph=60.0,
            offroad_kph=30.0,
        )
        self.assertIsNotNone(fast)
        self.assertEqual(fast.node_ids, (0, 2, 1))
        self.assertAlmostEqual(fast.forest_distance, 0.0)
        self.assertAlmostEqual(fast.offroad_distance, 80.0)
        self.assertAlmostEqual(fast.offroad_cost, 160.0)
        self.assertAlmostEqual(fast.weighted_distance, 160.0)

        normal = router.route(
            (10.0, 50.0),
            (50.0, 50.0),
            mode="normal",
            road_kph=60.0,
            offroad_kph=30.0,
        )
        self.assertIsNotNone(normal)
        self.assertEqual(normal.node_ids, (0, 1))
        self.assertAlmostEqual(normal.forest_distance, 40.0)
        self.assertAlmostEqual(normal.forest_cost, 40.0)
        self.assertAlmostEqual(normal.weighted_distance, 40.0)

    def test_offroad_factor_at_least_one(self):
        main = pack_graph(
            10,
            [(10.0, 50.0), (50.0, 50.0)],
            [
                (0, 1, FOREST, 40.0),
                (1, 0, FOREST, 40.0),
                (0, 1, ROAD, 80.0),
                (1, 0, ROAD, 80.0),
            ],
        )
        router = Router(make_navigation(main))
        fast = router.route(
            (10.0, 50.0),
            (50.0, 50.0),
            mode="fast",
            road_kph=30.0,
            offroad_kph=60.0,
        )
        self.assertIsNotNone(fast)
        # off is clamped to 1, forest is 3: forest 40*3=120 > road 80.
        self.assertAlmostEqual(fast.road_distance, 80.0)
        self.assertAlmostEqual(fast.forest_distance, 0.0)
        self.assertAlmostEqual(fast.weighted_distance, 80.0)

        normal = router.route(
            (10.0, 50.0),
            (50.0, 50.0),
            mode="normal",
            road_kph=30.0,
            offroad_kph=60.0,
        )
        self.assertIsNotNone(normal)
        self.assertAlmostEqual(normal.forest_distance, 40.0)
        self.assertAlmostEqual(normal.weighted_distance, 40.0)

    def test_nearest_node_buckets_radius_and_ties(self):
        main = pack_graph(
            10,
            [(10.0, 10.0), (20.0, 10.0)],
            [(0, 1, ROAD, 10.0), (1, 0, ROAD, 10.0)],
        )
        navigation = make_navigation(main)
        router = Router(navigation)
        self.assertEqual(router.nearest_node((10.2, 10.1)), 0)
        self.assertEqual(router.nearest_node((20.1, 9.8)), 1)
        # Midpoint is equidistant; lower node index wins the tie.
        self.assertEqual(router.nearest_node((15.0, 10.0)), 0)
        self.assertIsNone(router.nearest_node((95.0, 95.0)))
        self.assertEqual(router.nearest_node((95.0, 10.0), radius=90.0), 1)
        self.assertEqual(
            router.nearest_node((15.0, -90.0), scene=True), 0
        )  # scene z=-90 -> nav y=10
        self.assertIsNone(router.nearest_node((95.0, 10.0), radius=5.0))

    def test_unreachable_and_no_snap_return_none(self):
        main = pack_graph(
            10,
            [
                (10.0, 10.0),
                (20.0, 10.0),
                (70.0, 70.0),
                (80.0, 70.0),
            ],
            [
                (0, 1, ROAD, 10.0),
                (1, 0, ROAD, 10.0),
                (2, 3, ROAD, 10.0),
                (3, 2, ROAD, 10.0),
            ],
        )
        router = Router(make_navigation(main))
        # Both endpoints snap, but the two components are disconnected.
        self.assertIsNone(router.route((10.0, 10.0), (80.0, 70.0)))
        # Endpoint far outside the default snap radius.
        self.assertIsNone(router.route((95.0, 95.0), (80.0, 70.0)))

        empty = pack_graph(10, [(10.0, 10.0), (20.0, 10.0)], [])
        empty_router = Router(make_navigation(empty))
        self.assertIsNone(empty_router.route((10.0, 10.0), (20.0, 10.0)))
        self.assertIsNone(empty_router.nearest_node((10.0, 10.0)))

    def test_same_node_and_scene_estimate(self):
        result = self.road_field.route(
            (10.0, 50.0),
            (10.0, 50.0),
            mode="fast",
            road_kph=60.0,
            offroad_kph=20.0,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.node_ids, (0,))
        self.assertEqual(result.weighted_distance, 0.0)
        self.assertEqual(result.estimated_seconds, 0.0)

        scene_start = (10.0, -50.0)  # nav y = 50 with map height 100
        scene_goal = (90.0, -50.0)
        scene_result = self.road_field.route(
            scene_start,
            scene_goal,
            mode="fast",
            road_kph=60.0,
            offroad_kph=20.0,
            scene=True,
        )
        self.assertIsNotNone(scene_result)
        self.assertEqual(scene_result.node_ids, (0, 1, 2, 4))
        self.assertAlmostEqual(scene_result.estimated_seconds, 9.6)
        self.assertEqual(scene_result.path[0], (10.0, -50.0))
        self.assertEqual(scene_result.path[1], (10.0, -90.0))
        estimate = self.road_field.estimate(scene_start, scene_goal, 60.0, 20.0)
        self.assertIsNotNone(estimate)
        seconds, method = estimate
        self.assertAlmostEqual(seconds, 9.6)
        self.assertEqual(method, "main")
        self.assertIsNone(self.road_field.estimate((95.0, -5.0), scene_goal, 60.0, 20.0))

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            self.road_field.route((10.0, 50.0), (90.0, 50.0), mode="bogus")
        with self.assertRaises(ValueError):
            self.road_field.route((10.0, 50.0), (90.0, 50.0), road_kph=0.0)
        with self.assertRaises(ValueError):
            self.road_field.route(
                (float("nan"), 50.0), (90.0, 50.0), road_kph=60.0, offroad_kph=30.0
            )
        with self.assertRaises(ValueError):
            self.road_field.nearest_node((10.0, 50.0), radius=-1.0)
        with self.assertRaises(ValueError):
            self.road_field.route((10.0, 50.0), (90.0, 50.0), graph="missing")


class OptionalRealFileTests(unittest.TestCase):
    @staticmethod
    def _candidate_paths():
        candidates = [
            Path("/tmp/ba-ref/sandbox-nuclear-navigation.bin"),
            Path("assets/maps/navigation/nuclear-lenin/navigation.bin"),
            Path("exusiaiwei/ba-sandbox/public/maps/nuclearlenin/navigation.bin"),
        ]
        candidates.extend(sorted(Path("assets/maps").glob("*/navigation.bin")))
        candidates.extend(
            sorted(Path("exusiaiwei/ba-sandbox/public/maps").glob("*/navigation.bin"))
        )
        seen = set()
        for candidate in candidates:
            if candidate not in seen and candidate.is_file():
                seen.add(candidate)
                yield candidate

    def test_real_navigation_smoke_if_present(self):
        paths = list(self._candidate_paths())
        if not paths:
            self.skipTest("No real navigation.bin reference file available")
        navigation = load_navigation(paths[0])
        self.assertGreater(navigation.map_width, 0.0)
        self.assertGreater(navigation.map_height, 0.0)
        self.assertTrue(navigation.slug)
        self.assertGreater(navigation.main.n, 0)
        self.assertEqual(navigation.main.starts[-1], navigation.main.edges)
        self.assertGreater(navigation.roads.n, 0)
        self.assertEqual(navigation.roads.starts[-1], navigation.roads.edges)
        router = Router(navigation)
        main = navigation.main
        available_node = None
        for node in range(min(main.n, 1000)):
            if router.snap_node((main.x[node], main.y[node]), radius=1.0) is not None:
                available_node = node
                break
        self.assertIsNotNone(available_node)
        point = (main.x[available_node], main.y[available_node])
        result = router.route(
            point, point, mode="fast", road_kph=60.0, offroad_kph=30.0
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.node_ids, (available_node,))
        self.assertAlmostEqual(result.estimated_seconds, 0.0)

    def test_real_spawn_snap_if_reference_map_present(self):
        navigation_path = Path("assets/maps/navigation/nuclear-lenin/navigation.bin")
        map_path = navigation_path.with_name("map.json")
        if not (navigation_path.is_file() and map_path.is_file()):
            self.skipTest("Reference navigation/map pair not available")
        import json

        navigation = load_navigation(navigation_path)
        router = Router(navigation)
        info = json.loads(map_path.read_text(encoding="utf-8"))
        for spawn in info["spawns"][:6]:
            point = tuple(spawn["p"])
            node = router.nearest_node(point, radius=100.0)
            self.assertIsNotNone(node, spawn["name"])
            # Spawn map.json coordinates are already sandbox/navigation metres.
            self.assertIsNotNone(router.snap_node(point, radius=100.0))


if __name__ == "__main__":
    unittest.main()
