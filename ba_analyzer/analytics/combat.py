"""Convert semantic replay facts into engagement inputs and enrich the slices."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import Any

from ba_analyzer.analytics.engagements import (
    Engagement,
    EngagementAnalysisResult,
    EngagementConfig,
    EngagementEvent,
    TeamEngagementSummary,
    detect_engagements,
)
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord, UnitRecord
from ba_analyzer.parser.semantic import PositionSample, SemanticParseResult


class PositionBook:
    def __init__(self, semantic: SemanticParseResult):
        self.samples = {
            net_id: entity.positions
            for net_id, entity in semantic.entities.items()
        }
        self.times = {net_id: [sample.stream_time_ms for sample in samples] for net_id, samples in self.samples.items()}

    def at(self, net_id: int | None, stream_time_ms: int) -> PositionSample | None:
        if net_id is None:
            return None
        samples = self.samples.get(net_id, [])
        index = bisect_right(self.times.get(net_id, []), stream_time_ms) - 1
        return samples[index] if index >= 0 and not samples[index].is_local else None


@dataclass(frozen=True)
class MatchEngagement:
    engagement: Engagement
    nearest_objective: str | None
    nearest_objective_uid: int | None
    objective_distance_m: float | None
    objective_flipped_to: int | None
    supply_burned_kg: float
    supply_event_ids: tuple[str, ...]

    def as_dict(self, clock: ClockCalibration) -> dict[str, Any]:
        engagement = self.engagement
        return {
            "engagement_id": engagement.engagement_id,
            "start_stream_ms": engagement.start_stream_ms,
            "end_stream_ms": engagement.end_stream_ms,
            "start_s": clock.battle_time_s(engagement.start_stream_ms),
            "end_s": clock.battle_time_s(engagement.end_stream_ms),
            "duration_s": engagement.duration_ms / 1000.0,
            "center_x": engagement.center_x,
            "center_z": engagement.center_z,
            "nearest_objective": self.nearest_objective,
            "nearest_objective_uid": self.nearest_objective_uid,
            "objective_distance_m": self.objective_distance_m,
            "objective_flipped_to": self.objective_flipped_to,
            "event_ids": engagement.event_ids,
            "event_counts": engagement.event_counts,
            "event_count": engagement.event_count,
            "committed_value": engagement.committed_value,
            "lost_value": engagement.lost_value,
            "supply_burned_kg": self.supply_burned_kg,
            "supply_event_ids": self.supply_event_ids,
            "teams": [team.__dict__ for team in engagement.teams],
        }


@dataclass(frozen=True)
class SupplyDiagnostics:
    total_drop_count: int = 0
    assigned_drop_count: int = 0
    multi_candidate_drop_count: int = 0
    excluded_terminal_drop_count: int = 0
    excluded_terminal_drop_kg: float = 0.0
    total_stock_decrease_kg: float = 0.0
    assigned_stock_decrease_kg: float = 0.0
    assignment_radius_m: float = 1500.0

    @property
    def coverage(self) -> float:
        return self.assigned_stock_decrease_kg / self.total_stock_decrease_kg if self.total_stock_decrease_kg else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "coverage": self.coverage}


@dataclass(frozen=True)
class CombatAnalysis:
    engagements: tuple[MatchEngagement, ...]
    diagnostics: EngagementAnalysisResult
    supply_diagnostics: SupplyDiagnostics = SupplyDiagnostics()
    config: EngagementConfig = EngagementConfig()

    def as_dict(self, clock: ClockCalibration) -> dict[str, Any]:
        return {
            "engagements": [item.as_dict(clock) for item in self.engagements],
            "diagnostics": {
                "config": {
                    **self.config.__dict__,
                    "relevant_event_types": sorted(self.config.relevant_event_types),
                },
                "input_event_count": self.diagnostics.input_event_count,
                "clustered_event_count": self.diagnostics.clustered_event_count,
                "engagement_event_count": self.diagnostics.engagement_event_count,
                "unlocated_event_count": len(self.diagnostics.unlocated_events),
                "duplicate_event_count": self.diagnostics.duplicate_event_count,
                "discarded_cluster_count": len(self.diagnostics.discarded_clusters),
                "ignored_event_type_counts": self.diagnostics.ignored_event_type_counts,
                "supply": self.supply_diagnostics.as_dict(),
            },
        }


def _unit_context(match: MatchRecord) -> tuple[dict[int, UnitRecord], dict[int, int]]:
    units = {unit.net_id: unit for unit in match.units}
    teams = {player.player_id: player.team_id for player in match.players}
    return units, teams


def build_combat_events(match: MatchRecord, semantic: SemanticParseResult, clock: ClockCalibration) -> list[EngagementEvent]:
    """Build evidence events; no HP-drop attacker is invented."""
    positions = PositionBook(semantic)
    units, teams = _unit_context(match)
    events: list[EngagementEvent] = []

    def context(net_id: int | None) -> tuple[int | None, float]:
        unit = units.get(net_id) if net_id is not None else None
        if unit is None:
            return None, 0.0
        return teams.get(unit.owner_player_id), float(unit.cost)

    def location(net_id: int | None, time_ms: int) -> tuple[float | None, float | None]:
        sample = positions.at(net_id, time_ms)
        return (sample.map_xz if sample is not None else None) or (None, None)

    for index, shot in enumerate(semantic.shots):
        x = z = None
        if shot.target_net_id is not None:
            x, z = location(shot.target_net_id, shot.stream_time_ms)
        if (x is None or z is None) and shot.target_point is not None:
            x, z = shot.target_point[0], -shot.target_point[2]
        source_x, source_z = location(shot.shooter_net_id, shot.stream_time_ms)
        source_is_fallback = x is None or z is None
        if source_is_fallback:
            x, z = source_x, source_z
        actor_team, actor_cost = context(shot.shooter_net_id)
        victim_team, victim_cost = context(shot.target_net_id)
        events.append(EngagementEvent(
            event_id=f"shot:{index:06d}", stream_time_ms=shot.stream_time_ms,
            actor_net_id=shot.shooter_net_id, x=x, z=z, actor_team=actor_team,
            actor_cost=actor_cost, victim_net_id=shot.target_net_id,
            victim_team=victim_team, victim_cost=victim_cost, event_type="shot",
            source_x=source_x, source_z=source_z, source_is_fallback=source_is_fallback,
        ))

    for index, damage in enumerate(semantic.damages):
        x, z = location(damage.victim_net_id, damage.stream_time_ms)
        victim_team, victim_cost = context(damage.victim_net_id)
        events.append(EngagementEvent(
            event_id=f"damage:{index:06d}", stream_time_ms=damage.stream_time_ms,
            x=x, z=z, victim_net_id=damage.victim_net_id,
            victim_team=victim_team, victim_cost=victim_cost, event_type="damage",
        ))

    for index, death in enumerate(match.unit_deaths):
        if death.time_unix is None or clock.fight_start_unix is None:
            continue
        time_ms = clock.unix_to_stream_ms(death.time_unix)
        x, z = location(death.victim_net_id, time_ms)
        actor_team, actor_cost = context(death.killer_net_id)
        victim_team, victim_cost = context(death.victim_net_id)
        events.append(EngagementEvent(
            event_id=f"death:{index:06d}", stream_time_ms=time_ms,
            actor_net_id=death.killer_net_id, x=x, z=z, actor_team=actor_team,
            actor_cost=actor_cost, victim_net_id=death.victim_net_id,
            victim_team=victim_team, victim_cost=victim_cost, event_type="death",
        ))
    return events


def _objective_centers(map_info: dict[str, Any] | None) -> list[tuple[int, str, float, float]]:
    centers = []
    for zone in (map_info or {}).get("objectives", []):
        outline = zone.get("outline", [])
        if outline:
            centers.append((
                int(zone["uid"]), str(zone["name"]),
                sum(point[0] for point in outline) / len(outline),
                sum(point[1] for point in outline) / len(outline),
            ))
    return centers


def _supply_drops(match: MatchRecord, semantic: SemanticParseResult, positions: PositionBook):
    units, teams = _unit_context(match)
    for entity in semantic.entities.values():
        if entity.entity_kind != "Supply":
            continue
        samples = entity.supply_stock
        for index in range(1, len(samples)):
            previous, current = samples[index - 1], samples[index]
            amount = previous.value - current.value
            if amount <= 1e-6:
                continue
            # Terminal removal remains in coverage accounting but is not consumption.
            excluded_terminal = entity.end_stream_ms is not None and current.stream_time_ms >= entity.end_stream_ms - 100
            position = positions.at(entity.net_id, current.stream_time_ms)
            map_xz = position.map_xz if position else None
            yield {
                "event_id": f"supply:{entity.net_id}:{index}",
                "stream_time_ms": current.stream_time_ms,
                "x": map_xz[0] if map_xz else None,
                "z": map_xz[1] if map_xz else None,
                "team": teams.get(entity.owner_player_id),
                "amount": amount,
                "excluded_terminal": excluded_terminal,
            }


def analyze_combat(
    match: MatchRecord,
    semantic: SemanticParseResult,
    clock: ClockCalibration,
    *,
    map_info: dict[str, Any] | None = None,
    config: EngagementConfig = EngagementConfig(),
    supply_assignment_radius_m: float = 1500.0,
) -> CombatAnalysis:
    events = build_combat_events(match, semantic, clock)
    diagnostics = detect_engagements(events, config)
    positions = PositionBook(semantic)
    centers = _objective_centers(map_info)
    objectives = semantic.objectives
    enriched: list[MatchEngagement] = []

    for engagement in diagnostics.engagements:
        nearest = None
        if centers:
            uid, name, x, z = min(centers, key=lambda item: (item[2] - engagement.center_x) ** 2 + (item[3] - engagement.center_z) ** 2)
            distance = ((x - engagement.center_x) ** 2 + (z - engagement.center_z) ** 2) ** 0.5
            nearest = (uid, name, distance)
        flips = [
            event for event in objectives
            if engagement.start_stream_ms <= event.stream_time_ms <= engagement.end_stream_ms + 5000
            and nearest is not None and event.zone_id == nearest[0]
        ]
        enriched.append(MatchEngagement(
            engagement=engagement,
            nearest_objective=nearest[1] if nearest else None,
            nearest_objective_uid=nearest[0] if nearest else None,
            objective_distance_m=distance if nearest else None,
            objective_flipped_to=flips[-1].owner_team if flips else None,
            supply_burned_kg=0.0,
            supply_event_ids=(),
        ))

    # Assign each real supply-stock decrease to at most one nearby time-overlapping slice.
    assignments: dict[str, tuple[float, list[str], dict[int, float]]] = {
        item.engagement.engagement_id: (0.0, [], {}) for item in enriched
    }
    total_drop_count = assigned_drop_count = multi_candidate_drop_count = 0
    excluded_terminal_drop_count = 0
    excluded_terminal_drop_kg = 0.0
    total_stock_decrease = 0.0
    for drop in _supply_drops(match, semantic, positions):
        total_drop_count += 1
        total_stock_decrease += drop["amount"]
        if drop["excluded_terminal"]:
            excluded_terminal_drop_count += 1
            excluded_terminal_drop_kg += drop["amount"]
            continue
        if drop["x"] is None or drop["z"] is None:
            continue
        candidates = []
        for item in enriched:
            engagement = item.engagement
            if not engagement.start_stream_ms <= drop["stream_time_ms"] <= engagement.end_stream_ms:
                continue
            distance = ((drop["x"] - engagement.center_x) ** 2 + (drop["z"] - engagement.center_z) ** 2) ** 0.5
            if distance <= supply_assignment_radius_m:
                candidates.append((distance, item))
        if len(candidates) > 1:
            multi_candidate_drop_count += 1
        if not candidates:
            continue
        assigned_drop_count += 1
        _, selected = min(candidates, key=lambda value: (value[0], value[1].engagement.engagement_id))
        engagement_id = selected.engagement.engagement_id
        total, event_ids, by_team = assignments[engagement_id]
        total += drop["amount"]
        event_ids.append(drop["event_id"])
        by_team[drop["team"]] = by_team.get(drop["team"], 0.0) + drop["amount"]
        assignments[engagement_id] = (total, event_ids, by_team)

    final: list[MatchEngagement] = []
    for item in enriched:
        total, event_ids, by_team = assignments[item.engagement.engagement_id]
        teams_list = [
            replace(team, supply_burned=team.supply_burned + by_team.get(int(team.team), 0.0))
            if team.team in (0, 1) else team
            for team in item.engagement.teams
        ]
        existing_teams = {team.team for team in teams_list}
        for team_id, amount in sorted(by_team.items(), key=lambda item: (item[0] is None, item[0] if item[0] is not None else -1)):
            if team_id not in existing_teams and amount > 0:
                teams_list.append(TeamEngagementSummary(
                    team=team_id,
                    unit_net_ids=(),
                    committed_value=0.0,
                    lost_unit_net_ids=(),
                    lost_value=0.0,
                    supply_burned=amount,
                    event_count=0,
                ))
        teams = tuple(teams_list)
        final.append(replace(
            item,
            engagement=replace(item.engagement, teams=teams, supply_burned=item.engagement.supply_burned + total),
            supply_burned_kg=total,
            supply_event_ids=tuple(event_ids),
        ))
    return CombatAnalysis(
        tuple(final),
        diagnostics,
        SupplyDiagnostics(
            total_drop_count=total_drop_count,
            assigned_drop_count=assigned_drop_count,
            multi_candidate_drop_count=multi_candidate_drop_count,
            excluded_terminal_drop_count=excluded_terminal_drop_count,
            excluded_terminal_drop_kg=excluded_terminal_drop_kg,
            total_stock_decrease_kg=total_stock_decrease,
            assigned_stock_decrease_kg=sum(item.supply_burned_kg for item in final),
            assignment_radius_m=supply_assignment_radius_m,
        ),
        config=config,
    )
