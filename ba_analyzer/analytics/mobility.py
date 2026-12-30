"""Opening first-entry/capture timing and evidence-based mobility diagnostics (2.2)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord
from ba_analyzer.parser.semantic import PositionSample, SemanticParseResult


class RouteEstimator(Protocol):
    def estimate(self, start: tuple[float, float], end: tuple[float, float], road_kph: float, offroad_kph: float) -> tuple[float, str] | None:
        """Return (seconds, method) in BAX scene coordinates."""


@dataclass(frozen=True)
class EntryTiming:
    zone_uid: int
    zone_name: str
    unit_net_id: int
    player_id: int
    team_id: int
    unit_type_id: int
    unit_name: str
    spawn_s: float
    entry_s: float
    spawn_x: float
    spawn_z: float
    entry_x: float
    entry_z: float
    straight_distance_m: float
    traveled_distance_m: float
    route_ratio: float
    stationary_s: float
    max_stationary_s: float
    approach_speed_kph: float | None
    straight_line_eta_s: float | None
    nav_eta_s: float | None
    nav_method: str | None
    delay_vs_nav_s: float | None
    alerts: tuple[str, ...]
    path: tuple[tuple[float, float, float], ...] = ()
    baseline_note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__


@dataclass(frozen=True)
class ObjectiveTiming:
    zone_uid: int
    zone_name: str
    first_capture_s: float | None
    capturing_player_id: int | None
    capturing_team_id: int | None
    first_entries: tuple[EntryTiming, ...]


@dataclass(frozen=True)
class MobilityAnalysis:
    objectives: tuple[ObjectiveTiming, ...]
    entry_count: int
    navigation_status: str
    warnings: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "objectives": [
                {
                    "zone_uid": zone.zone_uid,
                    "zone_name": zone.zone_name,
                    "first_capture_s": zone.first_capture_s,
                    "capturing_player_id": zone.capturing_player_id,
                    "capturing_team_id": zone.capturing_team_id,
                    "first_entries": [entry.as_dict() for entry in zone.first_entries],
                }
                for zone in self.objectives
            ],
            "entry_count": self.entry_count,
            "navigation_status": self.navigation_status,
            "warnings": self.warnings,
        }


def point_in_polygon(x: float, z: float, polygon: list[list[float]]) -> bool:
    if len(polygon) < 3:
        return False
    inside = False
    previous = polygon[-1]
    for current in polygon:
        x1, z1 = previous
        x2, z2 = current
        if (z1 > z) != (z2 > z):
            intersection_x = (x2 - x1) * (z - z1) / (z2 - z1) + x1
            if x < intersection_x:
                inside = not inside
        previous = current
    return inside


def _distance(a: PositionSample, b: PositionSample) -> float:
    if a.x is None or a.z is None or b.x is None or b.z is None:
        return 0.0
    return ((a.x - b.x) ** 2 + (a.z - b.z) ** 2) ** 0.5


def _speed_kph(catalog: StaticCatalog, unit_type_id: int) -> tuple[float, float]:
    speed = catalog.units.get(unit_type_id, {}).get("speed", [0, 0])
    road = float(speed[0]) if len(speed) > 0 else 0.0
    offroad = float(speed[1]) if len(speed) > 1 else 0.0
    if offroad <= 0:
        offroad = road
    return road, offroad


def analyze_mobility(
    match: MatchRecord,
    semantic: SemanticParseResult,
    catalog: StaticCatalog,
    clock: ClockCalibration,
    map_info: dict[str, Any],
    *,
    router: RouteEstimator | None = None,
    start_s: float = -60.0,
    end_s: float = 300.0,
    max_entries_per_zone: int = 20,
) -> MobilityAnalysis:
    players = {player.player_id: player for player in match.players}
    teams = {player_id: player.team_id for player_id, player in players.items()}
    unit_entities = [
        entity for entity in semantic.entities.values()
        if entity.entity_kind == "Unit" and entity.unit_type_id is not None
        and catalog.unit_meta(entity.unit_type_id).get("type") in {"Vehicle", "Infantry"}
    ]
    captures: dict[int, Any] = {}
    for event in semantic.objectives:
        if event.taken and event.zone_id not in captures:
            captures[event.zone_id] = event
    objectives: list[ObjectiveTiming] = []
    warnings: set[str] = set()
    if router is None:
        warnings.add("Native navigation graph unavailable; only optimistic straight-line lower bounds are shown")

    for zone in map_info.get("objectives", []):
        uid = int(zone["uid"])
        polygon = zone["outline"]
        entries: list[EntryTiming] = []
        for entity in unit_entities:
            positions = [sample for sample in entity.positions if not sample.is_local and sample.map_xz is not None]
            if not positions:
                continue
            entry_sample = None
            for sample in positions:
                battle_s = clock.battle_time_s(sample.stream_time_ms)
                if battle_s < start_s:
                    continue
                if battle_s > end_s:
                    break
                map_xz = sample.map_xz
                if map_xz and point_in_polygon(map_xz[0], map_xz[1], polygon):
                    entry_sample = sample
                    break
            if entry_sample is None:
                continue
            spawn = positions[0]
            traveled = 0.0
            stationary = max_stationary = current_stationary = 0.0
            segments: list[tuple[float, float]] = []
            previous = spawn
            for sample in positions[1:]:
                if sample.stream_time_ms > entry_sample.stream_time_ms:
                    break
                dt = (sample.stream_time_ms - previous.stream_time_ms) / 1000.0
                distance = _distance(previous, sample)
                traveled += distance
                segments.append((distance, dt))
                if dt > 0 and distance < 0.5:
                    pause = min(dt, 5.0)
                    stationary += pause
                    current_stationary += pause
                    max_stationary = max(max_stationary, current_stationary)
                else:
                    current_stationary = 0.0
                previous = sample
            straight = _distance(spawn, entry_sample)
            spawn_s = clock.battle_time_s(spawn.stream_time_ms)
            entry_s = clock.battle_time_s(entry_sample.stream_time_ms)
            road_kph, offroad_kph = _speed_kph(catalog, int(entity.unit_type_id or 0))
            straight_eta = spawn_s + straight / (road_kph / 3.6) if road_kph > 0 else None
            approach_speed = None
            remaining = 500.0
            approach_time = 0.0
            for distance, dt in reversed(segments):
                if remaining <= 0:
                    break
                if distance <= 0:
                    continue
                fraction = min(1.0, remaining / distance)
                approach_time += dt * fraction
                remaining -= distance * fraction
            if approach_time > 0:
                approach_speed = (500.0 - max(0.0, remaining)) / approach_time * 3.6
            nav_eta = nav_delay = None
            nav_method = None
            elapsed = entry_s - spawn_s
            measured_speed = traveled / elapsed * 3.6 if elapsed > 0 else 0
            transport_possible = road_kph > 0 and measured_speed > 1.25 * max(road_kph, offroad_kph)
            if router is not None and road_kph > 0 and not transport_possible:
                estimate = router.estimate(spawn.map_xz, entry_sample.map_xz, road_kph, offroad_kph)
                if estimate is not None:
                    seconds, nav_method = estimate
                    nav_eta = spawn_s + seconds
                    nav_delay = entry_s - nav_eta
            observed_path = [sample for sample in positions if sample.stream_time_ms <= entry_sample.stream_time_ms]
            path_step = max(1, len(observed_path) // 70)
            path = observed_path[:-1:path_step] + [entry_sample]
            alerts = []
            if max_stationary >= 10:
                alerts.append("long_stationary_before_entry")
            elif entry_s - spawn_s >= 30 and stationary >= 30 and stationary / (entry_s - spawn_s) >= 0.60:
                alerts.append("excessive_idle_ratio_before_entry")
            if straight >= 200 and traveled / max(straight, 1.0) >= 1.8:
                alerts.append("detour_or_terrain_route")
            if not transport_possible and road_kph > 0 and approach_speed is not None and approach_speed < 0.4 * offroad_kph and traveled >= 500:
                alerts.append("slow_final_approach_possible_dismount")
            if nav_delay is not None and nav_delay >= 15 and not alerts:
                alerts.append("late_entry_unallocated_delay")
            team_id = teams.get(entity.owner_player_id, -1)
            entries.append(EntryTiming(
                zone_uid=uid,
                zone_name=str(zone["name"]),
                unit_net_id=entity.net_id,
                player_id=entity.owner_player_id,
                team_id=team_id,
                unit_type_id=int(entity.unit_type_id or 0),
                unit_name=catalog.unit_name(int(entity.unit_type_id or 0)),
                spawn_s=spawn_s,
                entry_s=entry_s,
                spawn_x=spawn.map_xz[0],
                spawn_z=spawn.map_xz[1],
                entry_x=entry_sample.map_xz[0],
                entry_z=entry_sample.map_xz[1],
                straight_distance_m=straight,
                traveled_distance_m=traveled,
                route_ratio=traveled / max(straight, 1.0),
                stationary_s=stationary,
                max_stationary_s=max_stationary,
                approach_speed_kph=approach_speed,
                straight_line_eta_s=straight_eta,
                nav_eta_s=nav_eta,
                nav_method=nav_method,
                delay_vs_nav_s=nav_delay,
                alerts=tuple(alerts),
                path=tuple((clock.battle_time_s(point.stream_time_ms), *point.map_xz) for point in path),
                baseline_note=("Observed movement exceeds the standalone speed profile; transport or a "
                               "position discontinuity is possible." if transport_possible else
                               "Standalone movement estimate using the static speed profile."),

            ))
        entries.sort(key=lambda entry: (entry.entry_s, entry.unit_net_id))
        capture = captures.get(uid)
        objectives.append(ObjectiveTiming(
            zone_uid=uid,
            zone_name=str(zone["name"]),
            first_capture_s=clock.battle_time_s(capture.stream_time_ms) if capture else None,
            capturing_player_id=capture.player_id if capture else None,
            capturing_team_id=capture.owner_team if capture else None,
            first_entries=tuple(entries[:max_entries_per_zone]),
        ))
    return MobilityAnalysis(
        objectives=tuple(objectives),
        entry_count=sum(len(zone.first_entries) for zone in objectives),
        navigation_status="native_graph_approximation" if router is not None else "straight_line_lower_bound_only",
        warnings=tuple(sorted(warnings)),
    )
