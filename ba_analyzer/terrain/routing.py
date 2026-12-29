"""Native Broken Arrow navigation graph decoding and routing.

The input is the gzipped ``public/maps/<slug>/navigation.bin`` BNG2 file
produced from the game's ``.ng`` / ``_roads.ng`` navigation data.  This
module only uses the Python standard library and deliberately stays a
lightweight approximation of the game's *main* navigation graph:

* all coordinates are map-internal metres (``sandbox navigation(x, y)``),
* BAX scene coordinates ``(x, z)`` are converted with
  ``nav_y = map_height + scene_z``,
* fast movement weights ROAD as 1, FIELD as ``road_kph / offroad_kph``
  (clamped to at least 1), and FOREST as three times the FIELD weight,
* seconds are reported in road-equivalent metres divided by road speed.

It does not call or reproduce the game's road subgraph splicing logic.
"""

from __future__ import annotations

from dataclasses import dataclass
import gzip
import heapq
import math
from pathlib import Path
import re
import struct
from typing import Iterable, Sequence
import zlib


# NavMeshAreas flags used by the game navigation graph.
FIELD = 1
ROAD = 8
FOREST = 16
LAND = FIELD | ROAD | FOREST

_MAGIC = b"BNG2"
_HEADER = struct.Struct("<4sII32s")
_GRAPH_HEADER = struct.Struct("<III")
_SLUG_RE = re.compile(r"[\x21-\x7e]+")
_FOREST_FACTOR = 3.0

# Internal edge categories.
_CAT_UNAVAILABLE = 0
_CAT_ROAD = 1
_CAT_FIELD = 2
_CAT_FOREST = 3


class NavigationFormatError(ValueError):
    """Raised when a BNG2 navigation file is malformed or truncated."""


@dataclass(frozen=True)
class Graph:
    """One decoded navigation graph in CSR form.

    ``starts`` has ``n + 1`` entries.  Edges ``starts[i]:starts[i + 1]``
    are the outgoing edges of node ``i``; ``targets[e]`` is an absolute
    node index, ``mask[e]`` carries NavMeshAreas flags, and ``length[e]``
    is the native edge length in metres.
    """

    n: int
    edges: int
    step: float
    x: tuple[float, ...]
    y: tuple[float, ...]
    height: tuple[float, ...]
    starts: tuple[int, ...]
    targets: tuple[int, ...]
    mask: tuple[int, ...]
    length: tuple[float, ...]


@dataclass(frozen=True)
class NavigationData:
    """Decoded BNG2 file: map dimensions, slug, main graph and road graph."""

    map_width: float
    map_height: float
    slug: str
    main: Graph
    roads: Graph

    def scene_to_nav(self, x: float, z: float) -> tuple[float, float]:
        return scene_to_nav(x, z, self.map_height)

    def nav_to_scene(self, x: float, y: float) -> tuple[float, float]:
        return nav_to_scene(x, y, self.map_height)


@dataclass(frozen=True)
class RouteResult:
    """Result of a native graph route.

    Distances are metres along the selected graph path.  ``road_cost``,
    ``offroad_cost`` and ``forest_cost`` are road-equivalent metres under
    the selected movement weights, and ``weighted_distance`` is their sum.
    ``estimated_seconds`` is ``weighted_distance / (road_kph / 3.6)``.
    ``path`` uses navigation coordinates unless the caller requested scene
    coordinates.
    """

    path: tuple[tuple[float, float], ...]
    node_ids: tuple[int, ...]
    weighted_distance: float
    estimated_seconds: float
    total_distance: float
    road_distance: float
    offroad_distance: float
    forest_distance: float
    road_cost: float
    offroad_cost: float
    forest_cost: float
    source: str
    diagnostics: tuple[str, ...]
    start_node: int
    goal_node: int
    mode: str


def scene_to_nav(x: float, z: float, map_height: float) -> tuple[float, float]:
    """Convert BAX scene ``(x, z)`` to navigation graph ``(x, y)``.

    BAX objective/unit scene positions normally have a negative ``z``;
    the navigation graph uses positive ``y`` measured from the map's
    south edge: ``nav_y = map_height + scene_z``.
    """

    x = float(x)
    z = float(z)
    map_height = float(map_height)
    if not (math.isfinite(x) and math.isfinite(z) and math.isfinite(map_height)):
        raise ValueError("Coordinates and map height must be finite")
    return (x, map_height + z)


def nav_to_scene(x: float, y: float, map_height: float) -> tuple[float, float]:
    """Convert navigation graph ``(x, y)`` to BAX scene ``(x, z)``."""

    x = float(x)
    y = float(y)
    map_height = float(map_height)
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(map_height)):
        raise ValueError("Coordinates and map height must be finite")
    return (x, y - map_height)


def _decode_slug(raw: bytes) -> str:
    head, separator, tail = raw.partition(b"\x00")
    if separator and any(tail):
        raise NavigationFormatError("Navigation slug has non-zero bytes after padding")
    if not head:
        raise NavigationFormatError("Navigation slug is empty")
    try:
        slug = head.decode("ascii")
    except UnicodeDecodeError as exc:
        raise NavigationFormatError("Navigation slug is not ASCII") from exc
    if not _SLUG_RE.fullmatch(slug):
        raise NavigationFormatError("Navigation slug contains invalid characters")
    return slug


def _unpack_tuple(fmt: str, data: bytes, offset: int) -> tuple:
    return struct.unpack_from(fmt, data, offset)


def _read_graph(data: bytes, offset: int, label: str) -> tuple[Graph, int]:
    if offset + _GRAPH_HEADER.size > len(data):
        raise NavigationFormatError(f"Truncated {label} graph header")
    n, edge_count, raw_step = _GRAPH_HEADER.unpack_from(data, offset)
    offset += _GRAPH_HEADER.size
    if n <= 0:
        raise NavigationFormatError(f"{label} graph has no nodes")
    if raw_step <= 0:
        raise NavigationFormatError(f"{label} graph has invalid step")
    required = n * 16 + edge_count * 12
    if required > len(data) - offset:
        raise NavigationFormatError(f"Truncated {label} graph arrays")

    x = _unpack_tuple(f"<{n}f", data, offset)
    offset += 4 * n
    y = _unpack_tuple(f"<{n}f", data, offset)
    offset += 4 * n
    height = _unpack_tuple(f"<{n}f", data, offset)
    offset += 4 * n
    degrees = _unpack_tuple(f"<{n}I", data, offset)
    offset += 4 * n

    if edge_count:
        delta = _unpack_tuple(f"<{edge_count}i", data, offset)
        offset += 4 * edge_count
        mask = _unpack_tuple(f"<{edge_count}I", data, offset)
        offset += 4 * edge_count
        length = _unpack_tuple(f"<{edge_count}f", data, offset)
        offset += 4 * edge_count
    else:
        delta = ()
        mask = ()
        length = ()

    starts = [0] * (n + 1)
    targets = [0] * edge_count
    cursor = 0
    for i in range(n):
        if not (
            math.isfinite(x[i])
            and math.isfinite(y[i])
            and math.isfinite(height[i])
        ):
            raise NavigationFormatError(f"{label} graph node {i} has non-finite coordinates")
        degree = degrees[i]
        if degree > edge_count - cursor:
            raise NavigationFormatError(f"{label} graph CSR exceeds edge count")
        for e in range(cursor, cursor + degree):
            target = i + delta[e]
            if target < 0 or target >= n:
                raise NavigationFormatError(f"{label} graph edge {e} target is out of range")
            edge_length = length[e]
            if not math.isfinite(edge_length) or edge_length < 0.0:
                raise NavigationFormatError(f"{label} graph edge {e} has invalid length")
            targets[e] = target
        cursor += degree
        starts[i + 1] = cursor
    if cursor != edge_count:
        raise NavigationFormatError(
            f"{label} graph CSR total {cursor} does not match edge count {edge_count}"
        )

    graph = Graph(
        n=n,
        edges=edge_count,
        step=float(raw_step),
        x=x,
        y=y,
        height=height,
        starts=tuple(starts),
        targets=tuple(targets),
        mask=mask,
        length=length,
    )
    return graph, offset


def decode_navigation(data: bytes | bytearray | memoryview) -> NavigationData:
    """Decode a raw (already decompressed) BNG2 payload."""

    payload = bytes(data)
    if len(payload) < _HEADER.size:
        raise NavigationFormatError("Truncated BNG2 header")
    magic, map_width, map_height, raw_slug = _HEADER.unpack_from(payload, 0)
    if magic != _MAGIC:
        raise NavigationFormatError("Invalid BNG2 magic")
    if map_width <= 0 or map_height <= 0:
        raise NavigationFormatError("Invalid BNG2 map dimensions")
    slug = _decode_slug(raw_slug)
    offset = _HEADER.size
    main, offset = _read_graph(payload, offset, "main")
    roads, offset = _read_graph(payload, offset, "roads")
    if offset != len(payload):
        raise NavigationFormatError(
            f"BNG2 payload has {len(payload) - offset} trailing bytes"
        )
    return NavigationData(
        map_width=float(map_width),
        map_height=float(map_height),
        slug=slug,
        main=main,
        roads=roads,
    )


def decode_navigation_gzip(data: bytes | bytearray | memoryview) -> NavigationData:
    """Decompress a gzipped BNG2 payload and decode it."""

    try:
        payload = gzip.decompress(bytes(data))
    except (OSError, EOFError, zlib.error) as exc:
        raise NavigationFormatError(f"Invalid gzip navigation data: {exc}") from exc
    return decode_navigation(payload)


def load_navigation(path: str | Path) -> NavigationData:
    """Read a gzipped ``navigation.bin`` file and decode it."""

    return decode_navigation_gzip(Path(path).read_bytes())


def _edge_category(mask: int) -> int:
    if mask == 0 or (mask & ~LAND):
        return _CAT_UNAVAILABLE
    if mask & FOREST:
        return _CAT_FOREST
    if mask & FIELD:
        return _CAT_FIELD
    if mask & ROAD:
        return _CAT_ROAD
    return _CAT_UNAVAILABLE


class _GraphIndex:
    """Routing index for one graph: edge categories, availability, buckets."""

    __slots__ = (
        "graph",
        "categories",
        "available",
        "buckets",
        "max_col",
        "max_row",
    )

    def __init__(self, graph: Graph, map_width: float, map_height: float) -> None:
        self.graph = graph
        categories = bytearray(graph.edges)
        for edge in range(graph.edges):
            categories[edge] = _edge_category(graph.mask[edge])
        self.categories = categories

        available = bytearray(graph.n)
        buckets: dict[tuple[int, int], list[int]] = {}
        step = graph.step
        max_col = 0
        max_row = 0
        for node in range(graph.n):
            node_x = graph.x[node]
            node_y = graph.y[node]
            if not (0.0 <= node_x < map_width and 0.0 <= node_y < map_height):
                continue
            start = graph.starts[node]
            end = graph.starts[node + 1]
            if not any(categories[edge] for edge in range(start, end)):
                continue
            available[node] = 1
            col = math.floor(node_x / step)
            row = math.floor(node_y / step)
            if col > max_col:
                max_col = col
            if row > max_row:
                max_row = row
            key = (col, row)
            bucket = buckets.get(key)
            if bucket is None:
                buckets[key] = [node]
            else:
                bucket.append(node)
        self.available = available
        self.buckets = buckets
        self.max_col = max_col
        self.max_row = max_row

    def nearest(
        self, point: tuple[float, float], radius: float
    ) -> tuple[int, float] | None:
        if not self.buckets:
            return None
        px, py = point
        step = self.graph.step
        cx = math.floor(px / step)
        cy = math.floor(py / step)
        span = int(math.ceil(radius / step))
        x0 = max(0, cx - span)
        x1 = min(self.max_col, cx + span)
        y0 = max(0, cy - span)
        y1 = min(self.max_row, cy + span)
        if x0 > x1 or y0 > y1:
            return None
        limit = radius * radius
        x = self.graph.x
        y = self.graph.y
        buckets = self.buckets
        best_node = -1
        best_distance = math.inf
        for row in range(y0, y1 + 1):
            for col in range(x0, x1 + 1):
                bucket = buckets.get((col, row))
                if bucket is None:
                    continue
                for node in bucket:
                    dx = x[node] - px
                    dy = y[node] - py
                    distance = dx * dx + dy * dy
                    if distance > limit:
                        continue
                    if distance < best_distance - 1e-12 or (
                        abs(distance - best_distance) <= 1e-12
                        and (best_node < 0 or node < best_node)
                    ):
                        best_distance = distance
                        best_node = node
        if best_node < 0:
            return None
        return best_node, math.sqrt(best_distance)


class Router:
    """Spatial-bucket snap + A* router over a decoded navigation graph.

    The default graph is the native *main* graph.  ``roads`` is decoded and
    indexed for inspection/optional use, but this class does not implement
    the game's road-subgraph entry/exit splicing.
    """

    def __init__(
        self,
        navigation: NavigationData,
        *,
        default_road_kph: float = 60.0,
        default_offroad_kph: float = 30.0,
    ) -> None:
        if not math.isfinite(default_road_kph) or default_road_kph <= 0.0:
            raise ValueError("default_road_kph must be positive and finite")
        if not math.isfinite(default_offroad_kph) or default_offroad_kph <= 0.0:
            raise ValueError("default_offroad_kph must be positive and finite")
        self.navigation = navigation
        self.default_road_kph = float(default_road_kph)
        self.default_offroad_kph = float(default_offroad_kph)
        self._indexes = {
            "main": _GraphIndex(navigation.main, navigation.map_width, navigation.map_height),
            "roads": _GraphIndex(navigation.roads, navigation.map_width, navigation.map_height),
        }

    def _index(self, graph: str) -> _GraphIndex:
        try:
            return self._indexes[graph]
        except KeyError as exc:
            if graph not in {"main", "roads"}:
                raise ValueError(f"Unknown navigation graph {graph!r}") from exc
            raise

    def nearest_node(
        self,
        point: tuple[float, float],
        radius: float | None = None,
        *,
        graph: str = "main",
        scene: bool = False,
    ) -> int | None:
        """Return the nearest available graph node within ``radius`` metres.

        ``radius`` defaults to ``sqrt(2) * step`` (the native start snap
        radius).  If ``scene`` is true, ``point`` is a BAX scene ``(x, z)``.
        """

        index = self._index(graph)
        if radius is None:
            radius = math.sqrt(2.0) * index.graph.step
        radius = float(radius)
        if not math.isfinite(radius) or radius <= 0.0:
            raise ValueError("Snap radius must be positive and finite")
        if len(point) != 2:
            raise ValueError("Point must have two coordinates")
        x, y = float(point[0]), float(point[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("Point coordinates must be finite")
        if scene:
            x, y = scene_to_nav(x, y, self.navigation.map_height)
        result = index.nearest((x, y), radius)
        return None if result is None else result[0]

    def snap_node(
        self,
        point: tuple[float, float],
        radius: float | None = None,
        *,
        graph: str = "main",
        scene: bool = False,
    ) -> tuple[int, float] | None:
        """Like :meth:`nearest_node`, but also returns the planar distance."""

        index = self._index(graph)
        if radius is None:
            radius = math.sqrt(2.0) * index.graph.step
        radius = float(radius)
        if not math.isfinite(radius) or radius <= 0.0:
            raise ValueError("Snap radius must be positive and finite")
        if len(point) != 2:
            raise ValueError("Point must have two coordinates")
        x, y = float(point[0]), float(point[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("Point coordinates must be finite")
        if scene:
            x, y = scene_to_nav(x, y, self.navigation.map_height)
        return index.nearest((x, y), radius)

    def _resolve_speeds(
        self, road_kph: float | None, offroad_kph: float | None
    ) -> tuple[float, float]:
        road = self.default_road_kph if road_kph is None else float(road_kph)
        offroad = self.default_offroad_kph if offroad_kph is None else float(offroad_kph)
        if not math.isfinite(road) or road <= 0.0:
            raise ValueError("road_kph must be positive and finite")
        if not math.isfinite(offroad) or offroad <= 0.0:
            raise ValueError("offroad_kph must be positive and finite")
        return road, offroad

    def route(
        self,
        start: tuple[float, float],
        goal: tuple[float, float],
        *,
        mode: str = "fast",
        road_kph: float | None = None,
        offroad_kph: float | None = None,
        scene: bool = False,
        graph: str = "main",
        start_radius: float | None = None,
        goal_radius: float | None = None,
    ) -> RouteResult | None:
        """Find a route on the navigation graph.

        ``mode`` is ``"fast"`` (terrain-weighted) or ``"normal"`` (also
        accepted as ``"move"``, all edge weights 1).  Input and output
        coordinates are navigation ``(x, y)`` by default; with ``scene=True``
        both input points and result path use BAX scene ``(x, z)``.

        Returns ``None`` if either endpoint cannot snap to an available node
        or if the goal is unreachable.
        """

        if mode not in {"fast", "normal", "move"}:
            raise ValueError(f"Unknown route mode {mode!r}")
        canonical_mode = "normal" if mode in {"normal", "move"} else "fast"
        road, offroad = self._resolve_speeds(road_kph, offroad_kph)
        off_factor = max(1.0, road / offroad)
        forest_factor = off_factor * _FOREST_FACTOR

        index = self._index(graph)
        g = index.graph
        if start_radius is None:
            radius_start = math.sqrt(2.0) * g.step
        else:
            radius_start = float(start_radius)
        if goal_radius is None:
            radius_goal = 4.0 * radius_start
        else:
            radius_goal = float(goal_radius)
        if not math.isfinite(radius_start) or radius_start <= 0.0:
            raise ValueError("start_radius must be positive and finite")
        if not math.isfinite(radius_goal) or radius_goal <= 0.0:
            raise ValueError("goal_radius must be positive and finite")

        try:
            start_x, start_y = float(start[0]), float(start[1])
            goal_x, goal_y = float(goal[0]), float(goal[1])
        except (TypeError, ValueError, IndexError) as exc:
            raise ValueError("Route endpoints must be two-coordinate points") from exc
        if not all(math.isfinite(v) for v in (start_x, start_y, goal_x, goal_y)):
            raise ValueError("Route endpoints must be finite")
        if scene:
            start_x, start_y = scene_to_nav(
                start_x, start_y, self.navigation.map_height
            )
            goal_x, goal_y = scene_to_nav(goal_x, goal_y, self.navigation.map_height)

        snapped_start = index.nearest((start_x, start_y), radius_start)
        if snapped_start is None:
            return None
        snapped_goal = index.nearest((goal_x, goal_y), radius_goal)
        if snapped_goal is None:
            return None
        start_node, start_snap_distance = snapped_start
        goal_node, goal_snap_distance = snapped_goal

        categories = index.categories
        available = index.available
        targets = g.targets
        lengths = g.length
        starts = g.starts
        xs = g.x
        ys = g.y

        if canonical_mode == "normal":
            factors = (0.0, 1.0, 1.0, 1.0)
            minimum_factor = 1.0
        else:
            factors = (
                0.0,
                1.0,
                off_factor,
                forest_factor,
            )
            minimum_factor = 1.0

        # A* with an admissible Euclidean heuristic (all usable factors >= 1).
        if start_node == goal_node:
            node_ids = (start_node,)
            edge_ids: tuple[int, ...] = ()
        else:
            goal_node_x = xs[goal_node]
            goal_node_y = ys[goal_node]
            best_cost: dict[int, float] = {start_node: 0.0}
            parent: dict[int, int] = {}
            via: dict[int, int] = {}
            closed: set[int] = set()
            start_h = minimum_factor * math.hypot(
                xs[start_node] - goal_node_x, ys[start_node] - goal_node_y
            )
            heap: list[tuple[float, float, int]] = [(start_h, 0.0, start_node)]
            found = False
            while heap:
                _, current_cost, node = heapq.heappop(heap)
                if node in closed:
                    continue
                known = best_cost.get(node)
                if known is None or current_cost > known + 1e-9:
                    continue
                if node == goal_node:
                    found = True
                    break
                closed.add(node)
                for edge in range(starts[node], starts[node + 1]):
                    category = categories[edge]
                    if category == _CAT_UNAVAILABLE:
                        continue
                    neighbor = targets[edge]
                    if neighbor in closed or not available[neighbor]:
                        continue
                    factor = factors[category]
                    new_cost = current_cost + lengths[edge] * factor
                    old_cost = best_cost.get(neighbor)
                    if old_cost is not None and old_cost <= new_cost + 1e-12:
                        continue
                    best_cost[neighbor] = new_cost
                    parent[neighbor] = node
                    via[neighbor] = edge
                    heuristic = minimum_factor * math.hypot(
                        xs[neighbor] - goal_node_x, ys[neighbor] - goal_node_y
                    )
                    heapq.heappush(
                        heap, (new_cost + heuristic, new_cost, neighbor)
                    )
            if not found:
                return None
            node_reverse: list[int] = []
            edge_reverse: list[int] = []
            cursor = goal_node
            while cursor != start_node:
                node_reverse.append(cursor)
                edge_reverse.append(via[cursor])
                cursor = parent[cursor]
            node_reverse.append(start_node)
            node_reverse.reverse()
            edge_reverse.reverse()
            node_ids = tuple(node_reverse)
            edge_ids = tuple(edge_reverse)

        road_distance = 0.0
        offroad_distance = 0.0
        forest_distance = 0.0
        road_cost = 0.0
        offroad_cost = 0.0
        forest_cost = 0.0
        for edge in edge_ids:
            length = lengths[edge]
            category = categories[edge]
            factor = factors[category]
            if category == _CAT_ROAD:
                road_distance += length
                road_cost += length * factor
            elif category == _CAT_FIELD:
                offroad_distance += length
                offroad_cost += length * factor
            else:
                forest_distance += length
                forest_cost += length * factor
        weighted_distance = road_cost + offroad_cost + forest_cost
        total_distance = road_distance + offroad_distance + forest_distance
        estimated_seconds = weighted_distance / (road / 3.6)

        if scene:
            map_height = self.navigation.map_height
            path = tuple(
                nav_to_scene(xs[node], ys[node], map_height) for node in node_ids
            )
        else:
            path = tuple((xs[node], ys[node]) for node in node_ids)

        diagnostics = (
            "native_main_graph_approximation" if graph == "main"
            else "native_roads_graph_approximation",
            "no_road_subgraph_splice",
        )
        return RouteResult(
            path=path,
            node_ids=node_ids,
            weighted_distance=weighted_distance,
            estimated_seconds=estimated_seconds,
            total_distance=total_distance,
            road_distance=road_distance,
            offroad_distance=offroad_distance,
            forest_distance=forest_distance,
            road_cost=road_cost,
            offroad_cost=offroad_cost,
            forest_cost=forest_cost,
            source=graph,
            diagnostics=diagnostics,
            start_node=start_node,
            goal_node=goal_node,
            mode=canonical_mode,
        )

    def route_scene(
        self,
        start_xz: tuple[float, float],
        goal_xz: tuple[float, float],
        **kwargs,
    ) -> RouteResult | None:
        """Convenience wrapper for :meth:`route` with BAX scene coordinates."""

        return self.route(start_xz, goal_xz, scene=True, **kwargs)

    def estimate(
        self,
        start_xz: tuple[float, float],
        end_xz: tuple[float, float],
        road_kph: float,
        offroad_kph: float,
    ) -> tuple[float, str] | None:
        """Return ``(seconds, method)`` in BAX scene coordinates, or ``None``.

        This matches the ``RouteEstimator`` protocol used by mobility
        analysis.  It always routes in fast (terrain-weighted) mode on the
        native main graph.
        """

        result = self.route(
            start_xz,
            end_xz,
            mode="fast",
            road_kph=road_kph,
            offroad_kph=offroad_kph,
            scene=True,
        )
        if result is None:
            return None
        return (result.estimated_seconds, result.source)


def iter_route_edges(result: RouteResult) -> Iterable[int]:
    """Return the node sequence as an iterable (small public helper)."""

    return iter(result.node_ids)
