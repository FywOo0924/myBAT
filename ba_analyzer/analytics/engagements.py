"""Spatio-temporal engagement slicing (feature 3.1, pure algorithm layer).

This module deliberately contains no UI, database, map or ROI dependencies.
It consumes combat-like events in map scene coordinates (``x``, ``z`` already
converted from Unity space) and produces deterministic, evidence-carrying
engagement slices.

Algorithm summary
-----------------
1. Coerce, deduplicate (by ``event_id``) and sort events by time.
2. Classify irrelevant event types and events without usable coordinates.
3. Sweep events in time order and assign each to the nearest currently active
   cluster within the configured temporal/spatial thresholds.  Active clusters
   are indexed in a uniform grid, so a normal event only checks its 3x3
   neighbourhood instead of all events/clusters.
4. A cluster is capped by both ``time_gap_ms`` and ``max_duration_ms``.  Events
   arriving after the duration cap start a new slice instead of chaining one
   battle across the whole match.  Expired clusters are removed lazily with a
   heap.
5. Finalize kept clusters (``>= min_events``), deduplicating committed/lost unit
   value by unit net id and keeping the full event evidence.

Expected complexity is ``O(n log n)`` for sorting/heap plus near-constant grid
look-ups per event; memory is ``O(n)``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import heapq
import math
from typing import Any

TeamKey = str | int | None

_EVENT_TYPE_ALIASES = {
    "fire": "shot",
    "firing": "shot",
    "shot": "shot",
    "shots": "shot",
    "hit": "damage",
    "hurt": "damage",
    "damage": "damage",
    "kill": "death",
    "killed": "death",
    "death": "death",
}


def _canonical_event_type(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    return _EVENT_TYPE_ALIASES.get(text, text)


def _non_negative_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number < 0.0:
        return default
    return number


def _coord(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_team(value: Any) -> TeamKey:
    if value is None:
        return None
    if isinstance(value, (int, str)):
        return value
    return str(value)


def _team_sort_key(team: TeamKey) -> tuple[int, float, str]:
    if team is None:
        return (2, 0.0, "")
    if isinstance(team, (int, float)) and not isinstance(team, bool):
        return (0, float(team), "")
    return (1, 0.0, str(team))


def _coord_sort_key(value: float | None) -> tuple[int, float]:
    if value is None:
        return (3, 0.0)
    if math.isnan(value):
        return (2, 0.0)
    if math.isinf(value):
        return (0 if value < 0 else 4, 0.0)
    return (1, value)


@dataclass(frozen=True)
class EngagementConfig:
    """Central, configurable thresholds for engagement slicing.

    The defaults are heuristics for the game scale (engine metres / stream ms),
    not game facts.  ``stream_time_ms`` may still include the pre-battle clock;
    that does not matter because only differences are used here.
    """

    time_gap_ms: int = 5_000
    spatial_radius: float = 150.0
    min_events: int = 2
    max_duration_ms: int = 45_000
    max_events_per_engagement: int | None = None
    relevant_event_types: frozenset[str] = frozenset({"shot", "damage", "death"})

    def __post_init__(self) -> None:
        if self.time_gap_ms < 0:
            raise ValueError("time_gap_ms must be >= 0")
        if not math.isfinite(float(self.spatial_radius)) or self.spatial_radius <= 0:
            raise ValueError("spatial_radius must be finite and > 0")
        if self.min_events < 1:
            raise ValueError("min_events must be >= 1")
        if self.max_duration_ms < 0:
            raise ValueError("max_duration_ms must be >= 0")
        if self.max_events_per_engagement is not None and self.max_events_per_engagement < 1:
            raise ValueError("max_events_per_engagement must be >= 1 when set")
        normalized_types = frozenset(_canonical_event_type(t) for t in self.relevant_event_types)
        object.__setattr__(self, "relevant_event_types", normalized_types)


@dataclass(frozen=True)
class EngagementEvent:
    """One input fact in map scene coordinates (``x``, ``z``).

    ``actor_*`` describes the acting/source unit; ``victim_*`` is optional and
    normally populated for damage/death events.  ``supply_cost`` is an optional
    supply/resource amount consumed by the event.  Coordinates may be ``None``;
    such facts are reported separately instead of being placed at (0, 0).
    """

    event_id: str
    stream_time_ms: int
    actor_net_id: int | None = None
    x: float | None = None
    z: float | None = None
    actor_team: TeamKey = None
    actor_cost: float = 0.0
    victim_net_id: int | None = None
    victim_team: TeamKey = None
    victim_cost: float = 0.0
    event_type: str = "shot"
    supply_cost: float = 0.0
    source_x: float | None = None
    source_z: float | None = None
    source_is_fallback: bool = False


@dataclass(frozen=True)
class TeamEngagementSummary:
    team: TeamKey
    unit_net_ids: tuple[int, ...]
    committed_value: float
    lost_unit_net_ids: tuple[int, ...]
    lost_value: float
    supply_burned: float
    event_count: int


@dataclass(frozen=True)
class Engagement:
    """A finalized local battle slice with complete event evidence."""

    engagement_id: str
    start_stream_ms: int
    end_stream_ms: int
    center_x: float
    center_z: float
    events: tuple[EngagementEvent, ...]
    teams: tuple[TeamEngagementSummary, ...]
    event_counts: dict[str, int]
    supply_burned: float
    committed_value: float
    lost_value: float

    @property
    def event_ids(self) -> tuple[str, ...]:
        return tuple(event.event_id for event in self.events)

    @property
    def event_count(self) -> int:
        return len(self.events)

    @property
    def center(self) -> tuple[float, float]:
        return (self.center_x, self.center_z)

    @property
    def duration_ms(self) -> int:
        return self.end_stream_ms - self.start_stream_ms

    def team(self, team: TeamKey) -> TeamEngagementSummary | None:
        for summary in self.teams:
            if summary.team == team:
                return summary
        return None


@dataclass(frozen=True)
class UnlocatedEvent:
    event_id: str
    stream_time_ms: int
    reason: str
    event: EngagementEvent


@dataclass(frozen=True)
class DiscardedCluster:
    """A spatially/temporally coherent cluster rejected by ``min_events``."""

    start_stream_ms: int
    end_stream_ms: int
    center_x: float
    center_z: float
    events: tuple[EngagementEvent, ...]
    reason: str = "below_min_events"

    @property
    def event_ids(self) -> tuple[str, ...]:
        return tuple(event.event_id for event in self.events)

    @property
    def event_count(self) -> int:
        return len(self.events)


@dataclass(frozen=True)
class EngagementAnalysisResult:
    config: EngagementConfig
    engagements: tuple[Engagement, ...]
    unlocated_events: tuple[UnlocatedEvent, ...]
    duplicate_event_ids: tuple[str, ...]
    duplicate_event_count: int
    ignored_event_ids: tuple[str, ...]
    ignored_event_type_counts: dict[str, int]
    discarded_clusters: tuple[DiscardedCluster, ...]
    input_event_count: int
    clustered_event_count: int

    @property
    def engagement_event_count(self) -> int:
        return sum(engagement.event_count for engagement in self.engagements)

    def engagement_for_event(self, event_id: str) -> Engagement | None:
        for engagement in self.engagements:
            if event_id in engagement.event_ids:
                return engagement
        return None


def coerce_event(raw: EngagementEvent | Mapping[str, Any] | Any) -> EngagementEvent:
    """Accept an ``EngagementEvent``, a mapping, or an attribute object."""
    if isinstance(raw, EngagementEvent):
        return EngagementEvent(
            event_id=str(raw.event_id),
            stream_time_ms=int(raw.stream_time_ms),
            actor_net_id=_optional_int(raw.actor_net_id),
            x=_coord(raw.x),
            z=_coord(raw.z),
            actor_team=_normalize_team(raw.actor_team),
            actor_cost=_non_negative_float(raw.actor_cost),
            victim_net_id=_optional_int(raw.victim_net_id),
            victim_team=_normalize_team(raw.victim_team),
            victim_cost=_non_negative_float(raw.victim_cost),
            event_type=_canonical_event_type(raw.event_type),
            supply_cost=_non_negative_float(raw.supply_cost),
            source_x=_coord(raw.source_x), source_z=_coord(raw.source_z),
            source_is_fallback=raw.source_is_fallback,
        )

    sentinel = object()

    def field_value(*names: str) -> Any:
        if isinstance(raw, Mapping):
            for name in names:
                if name in raw:
                    return raw[name]
            return sentinel
        for name in names:
            if hasattr(raw, name):
                return getattr(raw, name)
        return sentinel

    def value_or(*names: str, default: Any = None) -> Any:
        value = field_value(*names)
        return default if value is sentinel else value

    event_id = value_or("event_id", "id", default="")
    stream_time_ms = value_or("stream_time_ms", "time_ms", "time", default=0)
    return EngagementEvent(
        event_id=str(event_id),
        stream_time_ms=int(stream_time_ms),
        actor_net_id=_optional_int(value_or("actor_net_id", "actor_id", "net_id")),
        x=_coord(value_or("x")),
        z=_coord(value_or("z")),
        actor_team=_normalize_team(value_or("actor_team", "team")),
        actor_cost=_non_negative_float(value_or("actor_cost", "cost")),
        victim_net_id=_optional_int(value_or("victim_net_id", "victim_id")),
        victim_team=_normalize_team(value_or("victim_team")),
        victim_cost=_non_negative_float(value_or("victim_cost")),
        event_type=_canonical_event_type(value_or("event_type", "type", default="shot")),
        supply_cost=_non_negative_float(value_or("supply_cost", "supply")),
        source_x=_coord(value_or("source_x")), source_z=_coord(value_or("source_z")),
        source_is_fallback=bool(value_or("source_is_fallback", default=False)),
    )


def _event_sort_key(event: EngagementEvent) -> tuple[Any, ...]:
    def opt_int(value: int | None) -> tuple[int, int]:
        return (1, 0) if value is None else (0, value)

    return (
        event.stream_time_ms,
        event.event_id,
        event.event_type,
        _team_sort_key(event.actor_team),
        opt_int(event.actor_net_id),
        _coord_sort_key(event.x),
        _coord_sort_key(event.z),
        event.actor_cost,
        _team_sort_key(event.victim_team),
        opt_int(event.victim_net_id),
        event.victim_cost,
        event.supply_cost,
    )


@dataclass
class _MutableCluster:
    cluster_id: int
    events: list[EngagementEvent] = field(default_factory=list)
    sum_x: float = 0.0
    sum_z: float = 0.0
    first_time: int = 0
    last_time: int = 0
    version: int = 0

    @property
    def center_x(self) -> float:
        return self.sum_x / len(self.events)

    @property
    def center_z(self) -> float:
        return self.sum_z / len(self.events)


def _cell_of(x: float, z: float, cell_size: float) -> tuple[int, int]:
    return (math.floor(x / cell_size), math.floor(z / cell_size))


def _finalize_cluster(cluster: _MutableCluster, config: EngagementConfig, index: int) -> Engagement:
    events = tuple(sorted(cluster.events, key=lambda event: (event.stream_time_ms, event.event_id)))
    event_counts = dict(sorted(Counter(event.event_type for event in events).items()))

    # net_id -> [team, max cost seen] so repeated events never double-count value.
    unit_values: dict[int, list[Any]] = {}
    lost_values: dict[int, list[Any]] = {}

    def register_unit(store: dict[int, list[Any]], net_id: int | None, team: TeamKey, cost: float) -> None:
        if net_id is None:
            return
        existing = store.get(net_id)
        if existing is None:
            store[net_id] = [team, cost]
            return
        if existing[0] is None and team is not None:
            existing[0] = team
        if cost > existing[1]:
            existing[1] = cost

    team_events: dict[TeamKey, set[str]] = defaultdict(set)
    team_supply: dict[TeamKey, float] = defaultdict(float)
    total_supply = 0.0

    for event in events:
        register_unit(unit_values, event.actor_net_id, event.actor_team, event.actor_cost)
        register_unit(unit_values, event.victim_net_id, event.victim_team, event.victim_cost)

        involved_teams: set[TeamKey] = set()
        if event.actor_net_id is not None or event.actor_team is not None:
            involved_teams.add(event.actor_team)
        if event.victim_net_id is not None or event.victim_team is not None:
            involved_teams.add(event.victim_team)
        for team in involved_teams:
            team_events[team].add(event.event_id)

        if event.supply_cost > 0.0:
            total_supply += event.supply_cost
            supply_team = event.actor_team if event.actor_team is not None else event.victim_team
            team_supply[supply_team] += event.supply_cost
            team_events.setdefault(supply_team, set())

        if event.event_type == "death" and event.victim_net_id is not None:
            register_unit(lost_values, event.victim_net_id, event.victim_team, event.victim_cost)

    # A death event may omit victim_cost; fall back to the unit's committed cost.
    for net_id, lost in lost_values.items():
        committed = unit_values.get(net_id)
        if committed is not None and lost[1] <= 0.0:
            lost[1] = committed[1]
            if lost[0] is None:
                lost[0] = committed[0]

    all_teams: set[TeamKey] = set(team_events) | set(team_supply)
    for team, _ in unit_values.values():
        all_teams.add(team)
    for team, _ in lost_values.values():
        all_teams.add(team)

    team_summaries: list[TeamEngagementSummary] = []
    for team in sorted(all_teams, key=_team_sort_key):
        member_ids = sorted(
            net_id for net_id, (unit_team, _cost) in unit_values.items() if unit_team == team
        )
        committed_value = sum(unit_values[net_id][1] for net_id in member_ids)
        lost_ids = sorted(
            net_id for net_id, (lost_team, _cost) in lost_values.items() if lost_team == team
        )
        lost_value = sum(lost_values[net_id][1] for net_id in lost_ids)
        team_summaries.append(
            TeamEngagementSummary(
                team=team,
                unit_net_ids=tuple(member_ids),
                committed_value=committed_value,
                lost_unit_net_ids=tuple(lost_ids),
                lost_value=lost_value,
                supply_burned=team_supply.get(team, 0.0),
                event_count=len(team_events.get(team, ())),
            )
        )

    committed_total = sum(summary.committed_value for summary in team_summaries)
    lost_total = sum(summary.lost_value for summary in team_summaries)

    return Engagement(
        engagement_id=f"eng-{index:04d}",
        start_stream_ms=events[0].stream_time_ms,
        end_stream_ms=events[-1].stream_time_ms,
        center_x=cluster.center_x,
        center_z=cluster.center_z,
        events=events,
        teams=tuple(team_summaries),
        event_counts=event_counts,
        supply_burned=total_supply,
        committed_value=committed_total,
        lost_value=lost_total,
    )


def detect_engagements(
    events: Iterable[EngagementEvent | Mapping[str, Any] | Any],
    config: EngagementConfig = EngagementConfig(),
) -> EngagementAnalysisResult:
    """Cluster combat events into deterministic local engagement slices."""
    raw_events = list(events)
    input_count = len(raw_events)
    coerced = sorted((coerce_event(raw) for raw in raw_events), key=_event_sort_key)

    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()
    duplicate_count = 0
    unique_events: list[EngagementEvent] = []
    for event in coerced:
        if event.event_id in seen_ids:
            duplicate_count += 1
            duplicate_ids.add(event.event_id)
            continue
        seen_ids.add(event.event_id)
        unique_events.append(event)

    ignored_ids: list[str] = []
    ignored_type_counts: dict[str, int] = {}
    unlocated: list[UnlocatedEvent] = []
    located_events: list[EngagementEvent] = []

    for event in unique_events:
        if event.event_type not in config.relevant_event_types:
            ignored_ids.append(event.event_id)
            ignored_type_counts[event.event_type] = ignored_type_counts.get(event.event_type, 0) + 1
            continue
        if event.x is None or event.z is None:
            unlocated.append(
                UnlocatedEvent(event.event_id, event.stream_time_ms, "missing_coordinates", event)
            )
            continue
        if not math.isfinite(event.x) or not math.isfinite(event.z):
            unlocated.append(
                UnlocatedEvent(event.event_id, event.stream_time_ms, "non_finite_coordinates", event)
            )
            continue
        located_events.append(event)

    cell_size = float(config.spatial_radius)
    radius_sq = float(config.spatial_radius) ** 2
    grid: dict[tuple[int, int], set[int]] = {}
    clusters: list[_MutableCluster] = []
    active: dict[int, _MutableCluster] = {}
    expiration_heap: list[tuple[int, int, int]] = []

    def add_to_grid(cluster: _MutableCluster) -> None:
        cell = _cell_of(cluster.center_x, cluster.center_z, cell_size)
        grid.setdefault(cell, set()).add(cluster.cluster_id)

    def remove_from_grid(cluster: _MutableCluster) -> None:
        cell = _cell_of(cluster.center_x, cluster.center_z, cell_size)
        bucket = grid.get(cell)
        if bucket is not None:
            bucket.discard(cluster.cluster_id)
            if not bucket:
                del grid[cell]

    def expire_before(timestamp_ms: int) -> None:
        while expiration_heap and expiration_heap[0][0] < timestamp_ms:
            expire_at, cluster_id, version = heapq.heappop(expiration_heap)
            cluster = active.get(cluster_id)
            if cluster is None or cluster.version != version:
                continue
            remove_from_grid(cluster)
            del active[cluster_id]

    # Active clusters in a 3x3 cell neighbourhood are enough because the grid
    # cell size equals spatial_radius.
    for event in located_events:
        timestamp = event.stream_time_ms
        expire_before(timestamp)
        x = float(event.x)  # type: ignore[arg-type]
        z = float(event.z)  # type: ignore[arg-type]
        cell_x, cell_z = _cell_of(x, z, cell_size)

        best_cluster: _MutableCluster | None = None
        best_key: tuple[float, int] | None = None
        for offset_x in (-1, 0, 1):
            for offset_z in (-1, 0, 1):
                for cluster_id in grid.get((cell_x + offset_x, cell_z + offset_z), ()):
                    cluster = active.get(cluster_id)
                    if cluster is None:
                        continue
                    if config.max_events_per_engagement is not None and len(
                        cluster.events
                    ) >= config.max_events_per_engagement:
                        continue
                    if timestamp - cluster.last_time > config.time_gap_ms:
                        continue
                    if timestamp - cluster.first_time > config.max_duration_ms:
                        continue
                    dx = x - cluster.center_x
                    dz = z - cluster.center_z
                    distance_sq = dx * dx + dz * dz
                    if distance_sq > radius_sq:
                        continue
                    key = (distance_sq, cluster.cluster_id)
                    if best_key is None or key < best_key:
                        best_key = key
                        best_cluster = cluster

        if best_cluster is None:
            cluster = _MutableCluster(
                cluster_id=len(clusters),
                events=[event],
                sum_x=x,
                sum_z=z,
                first_time=timestamp,
                last_time=timestamp,
                version=0,
            )
            clusters.append(cluster)
            active[cluster.cluster_id] = cluster
            add_to_grid(cluster)
            expire_at = min(
                timestamp + config.time_gap_ms,
                timestamp + config.max_duration_ms,
            )
            heapq.heappush(expiration_heap, (expire_at, cluster.cluster_id, cluster.version))
            continue

        old_cell = _cell_of(best_cluster.center_x, best_cluster.center_z, cell_size)
        best_cluster.events.append(event)
        best_cluster.sum_x += x
        best_cluster.sum_z += z
        best_cluster.last_time = timestamp
        best_cluster.version += 1
        new_cell = _cell_of(best_cluster.center_x, best_cluster.center_z, cell_size)
        if old_cell != new_cell:
            bucket = grid.get(old_cell)
            if bucket is not None:
                bucket.discard(best_cluster.cluster_id)
                if not bucket:
                    del grid[old_cell]
            grid.setdefault(new_cell, set()).add(best_cluster.cluster_id)
        expire_at = min(
            timestamp + config.time_gap_ms,
            best_cluster.first_time + config.max_duration_ms,
        )
        heapq.heappush(
            expiration_heap, (expire_at, best_cluster.cluster_id, best_cluster.version)
        )

    kept: list[Engagement] = []
    discarded: list[DiscardedCluster] = []
    for cluster in clusters:
        ordered_events = tuple(
            sorted(cluster.events, key=lambda event: (event.stream_time_ms, event.event_id))
        )
        if len(ordered_events) < config.min_events:
            discarded.append(
                DiscardedCluster(
                    start_stream_ms=ordered_events[0].stream_time_ms,
                    end_stream_ms=ordered_events[-1].stream_time_ms,
                    center_x=cluster.center_x,
                    center_z=cluster.center_z,
                    events=ordered_events,
                )
            )
            continue
        kept.append(_finalize_cluster(cluster, config, 0))

    kept.sort(
        key=lambda engagement: (
            engagement.start_stream_ms,
            engagement.end_stream_ms,
            engagement.center_x,
            engagement.center_z,
            engagement.events[0].event_id,
        )
    )
    # Reassign deterministic ids after ordering by physical slice.
    numbered: list[Engagement] = []
    for index, engagement in enumerate(kept, start=1):
        numbered.append(
            Engagement(
                engagement_id=f"eng-{index:04d}",
                start_stream_ms=engagement.start_stream_ms,
                end_stream_ms=engagement.end_stream_ms,
                center_x=engagement.center_x,
                center_z=engagement.center_z,
                events=engagement.events,
                teams=engagement.teams,
                event_counts=engagement.event_counts,
                supply_burned=engagement.supply_burned,
                committed_value=engagement.committed_value,
                lost_value=engagement.lost_value,
            )
        )
    discarded.sort(
        key=lambda entry: (
            entry.start_stream_ms,
            entry.end_stream_ms,
            entry.center_x,
            entry.center_z,
            entry.events[0].event_id,
        )
    )

    return EngagementAnalysisResult(
        config=config,
        engagements=tuple(numbered),
        unlocated_events=tuple(sorted(unlocated, key=lambda item: (item.stream_time_ms, item.event_id))),
        duplicate_event_ids=tuple(sorted(duplicate_ids)),
        duplicate_event_count=duplicate_count,
        ignored_event_ids=tuple(sorted(ignored_ids)),
        ignored_event_type_counts=dict(sorted(ignored_type_counts.items())),
        discarded_clusters=tuple(discarded),
        input_event_count=input_count,
        clustered_event_count=len(located_events),
    )


# Alias kept for callers that prefer the clustering-oriented name.
cluster_engagements = detect_engagements
