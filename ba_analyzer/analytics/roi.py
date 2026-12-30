"""Confidence-labelled estimated economic ROI (feature 3.2).

The numerator never adds a second full kill value.  Direct value comes from
HP fractions of victims; residual reported damage uses explicit match-level
conversion assumptions.  Supply kg is shown separately until a real point
conversion is calibrated.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Any

from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.model_parser import MatchRecord, UnitRecord
from ba_analyzer.parser.semantic import DamageRecord, SemanticParseResult, ShotRecord


@dataclass(frozen=True)
class ROIConfig:
    max_attribution_delay_ms: int = 5000
    supply_points_per_kg: float = 0.0
    include_residual_estimate: bool = True
    cap_victim_value_at_cost: bool = True

    def __post_init__(self) -> None:
        if self.max_attribution_delay_ms < 0:
            raise ValueError("max_attribution_delay_ms must be >= 0")
        if self.supply_points_per_kg < 0:
            raise ValueError("supply_points_per_kg must be >= 0")


@dataclass(frozen=True)
class DamageAttribution:
    damage_index: int
    shot_index: int
    attacker_net_id: int
    victim_net_id: int
    delay_ms: int
    confidence: float


@dataclass(frozen=True)
class UnitROI:
    net_id: int
    owner_player_id: int
    cost: int
    refund_value: float
    supply_kg: float
    supply_cost_points: float
    net_investment: float
    reported_damage: float
    direct_hp_damage: float
    direct_damage_value: float
    confidence_weighted_direct_value: float
    residual_estimated_value: float
    estimated_damage_value: float
    estimated_economic_roi: float | None
    direct_economic_roi: float | None
    attribution_coverage: float
    kill_count: int
    kill_value: int
    kill_participation: float
    method: str
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class ROIAnalysis:
    units: dict[int, UnitROI]
    attributions: tuple[DamageAttribution, ...]
    match_effective_damage_ratio: float
    match_value_per_hp: float
    total_effective_hp_damage: float
    total_effective_damage_value: float
    uncapped_effective_damage_value: float
    victims_over_cost_count: int
    config: ROIConfig

    def as_dict(self) -> dict[str, Any]:
        return {
            "config": self.config.__dict__,
            "match_effective_damage_ratio": self.match_effective_damage_ratio,
            "match_value_per_hp": self.match_value_per_hp,
            "total_effective_hp_damage": self.total_effective_hp_damage,
            "total_effective_damage_value": self.total_effective_damage_value,
            "uncapped_effective_damage_value": self.uncapped_effective_damage_value,
            "victims_over_cost_count": self.victims_over_cost_count,
            "attribution_count": len(self.attributions),
            "units": {str(net_id): roi.__dict__ for net_id, roi in self.units.items()},
        }


def _damage_values(
    match: MatchRecord,
    semantic: SemanticParseResult,
    catalog: StaticCatalog,
    config: ROIConfig,
) -> tuple[dict[int, float], float, float, int]:
    units = {unit.net_id: unit for unit in match.units}
    values: dict[int, float] = {}
    remaining_value = {net_id: float(unit.cost) for net_id, unit in units.items()}
    uncapped_total = 0.0
    victims_over_cost: set[int] = set()
    for index, damage in enumerate(semantic.damages):
        victim = units.get(damage.victim_net_id)
        if victim is None:
            continue
        entity = semantic.entities.get(damage.victim_net_id)
        spawn_health = entity.health[0].value if entity is not None and entity.health else None
        max_health = spawn_health if spawn_health is not None and spawn_health > 0 else catalog.max_health(victim.unit_type_id, victim.option_ids)
        if max_health is None or max_health <= 0:
            continue
        raw_value = victim.cost * min(damage.amount / max_health, 1.0)
        uncapped_total += raw_value
        value = raw_value
        if config.cap_victim_value_at_cost:
            value = min(raw_value, remaining_value[victim.net_id])
            remaining_value[victim.net_id] = max(0.0, remaining_value[victim.net_id] - value)
            if raw_value > value:
                victims_over_cost.add(victim.net_id)
        values[index] = value
    return values, sum(values.values()), uncapped_total, len(victims_over_cost)


def attribute_direct_damage(
    match: MatchRecord,
    semantic: SemanticParseResult,
    config: ROIConfig,
) -> tuple[DamageAttribution, ...]:
    """One-to-one nearest targeted-shot attribution; no area-hit guesswork."""
    units = {unit.net_id: unit for unit in match.units}
    teams = {player.player_id: player.team_id for player in match.players}

    def team(net_id: int) -> int | None:
        unit = units.get(net_id)
        return teams.get(unit.owner_player_id) if unit else None

    by_target: dict[int, list[tuple[int, ShotRecord]]] = {}
    for index, shot in enumerate(semantic.shots):
        if shot.target_net_id is None or team(shot.shooter_net_id) is None:
            continue
        by_target.setdefault(shot.target_net_id, []).append((index, shot))
    times_by_target = {target: [shot.stream_time_ms for _, shot in candidates]
                       for target, candidates in by_target.items()}
    used_shots: set[int] = set()
    attributions: list[DamageAttribution] = []
    for damage_index, damage in enumerate(semantic.damages):
        candidates = by_target.get(damage.victim_net_id, [])
        if not candidates:
            continue
        times = times_by_target[damage.victim_net_id]
        cursor = bisect_right(times, damage.stream_time_ms) - 1
        selected = None
        while cursor >= 0:
            shot_index, shot = candidates[cursor]
            delay = damage.stream_time_ms - shot.stream_time_ms
            if delay > config.max_attribution_delay_ms:
                break
            cursor -= 1
            if shot_index in used_shots or team(shot.shooter_net_id) == team(damage.victim_net_id):
                continue
            selected = (shot_index, shot, delay)
            break
        if selected is None:
            continue
        shot_index, shot, delay = selected
        used_shots.add(shot_index)
        confidence = max(0.20, 0.85 - 0.50 * delay / max(1, config.max_attribution_delay_ms))
        attributions.append(DamageAttribution(
            damage_index=damage_index,
            shot_index=shot_index,
            attacker_net_id=shot.shooter_net_id,
            victim_net_id=damage.victim_net_id,
            delay_ms=delay,
            confidence=confidence,
        ))
    return tuple(attributions)


def analyze_roi(
    match: MatchRecord,
    semantic: SemanticParseResult,
    catalog: StaticCatalog,
    config: ROIConfig = ROIConfig(),
) -> ROIAnalysis:
    values, total_value, uncapped_value, victims_over_cost = _damage_values(match, semantic, catalog, config)
    total_hp = sum(damage.amount for damage in semantic.damages)
    total_received = sum(max(0.0, unit.damage_received) for unit in match.units)
    effective_ratio = min(1.0, total_hp / total_received) if total_received > 0 else 0.0
    value_per_hp = total_value / total_hp if total_hp > 0 else 0.0
    attributions = attribute_direct_damage(match, semantic, config)
    by_attacker: dict[int, list[DamageAttribution]] = {}
    for attribution in attributions:
        by_attacker.setdefault(attribution.attacker_net_id, []).append(attribution)
    kill_value_by_unit = {unit.net_id: 0 for unit in match.units}
    kill_count_by_unit = {unit.net_id: 0 for unit in match.units}
    units_by_id = {unit.net_id: unit for unit in match.units}
    for death in match.unit_deaths:
        if death.killer_net_id in kill_count_by_unit:
            kill_count_by_unit[death.killer_net_id] += 1
            victim = units_by_id.get(death.victim_net_id)
            if victim:
                kill_value_by_unit[death.killer_net_id] += victim.cost

    refunds_by_player = {player.player_id: player.total_refunded_unit_score for player in match.players}
    refunded_cost_by_player: dict[int, int] = {}
    refunded_count_by_player: dict[int, int] = {}
    for unit in match.units:
        if unit.was_refunded:
            owner = unit.owner_player_id
            refunded_cost_by_player[owner] = refunded_cost_by_player.get(owner, 0) + unit.cost
            refunded_count_by_player[owner] = refunded_count_by_player.get(owner, 0) + 1

    results: dict[int, UnitROI] = {}
    for unit in match.units:
        direct = by_attacker.get(unit.net_id, [])
        direct_hp = sum(semantic.damages[item.damage_index].amount for item in direct)
        direct_value = sum(values.get(item.damage_index, 0.0) for item in direct)
        weighted_direct = sum(values.get(item.damage_index, 0.0) * item.confidence for item in direct)
        reported = max(0.0, unit.damage_dealt - unit.friendly_damage_dealt)
        residual_value = 0.0
        if config.include_residual_estimate:
            residual_raw = max(0.0, reported - direct_hp)
            residual_value = residual_raw * effective_ratio * value_per_hp
        estimated_value = weighted_direct + residual_value
        refund = 0.0
        refund_warning = None
        if unit.was_refunded:
            total = refunds_by_player.get(unit.owner_player_id, 0)
            refunded_cost = refunded_cost_by_player.get(unit.owner_player_id, 0)
            if total > 0 and refunded_cost > 0:
                refund = total * unit.cost / refunded_cost
                if refunded_count_by_player[unit.owner_player_id] > 1:
                    refund_warning = ("refund_cost_reconciles_with_player_total" if total == refunded_cost
                                      else "refund_allocated_from_player_total_by_cost")
            else:
                refund_warning = "refund_amount_unavailable"
        supply_cost = unit.supply_consumed * config.supply_points_per_kg
        net_investment = unit.cost + supply_cost - refund
        roi = estimated_value / net_investment if net_investment > 1e-9 and refund_warning != "refund_amount_unavailable" else None
        direct_roi = weighted_direct / net_investment if roi is not None and direct else None
        warnings = [refund_warning] if refund_warning else []
        if config.supply_points_per_kg == 0 and unit.supply_consumed > 0:
            warnings.append("supply_kg_excluded_until_point_conversion_is_calibrated")
        if config.include_residual_estimate and residual_value > 0:
            warnings.append("residual_uses_match_average_hp_and_target_value_conversion")
        if net_investment <= 1e-9:
            warnings.append("fully_refunded_or_zero_net_investment_roi_undefined")
        results[unit.net_id] = UnitROI(
            net_id=unit.net_id,
            owner_player_id=unit.owner_player_id,
            cost=unit.cost,
            refund_value=refund,
            supply_kg=unit.supply_consumed,
            supply_cost_points=supply_cost,
            net_investment=net_investment,
            reported_damage=reported,
            direct_hp_damage=direct_hp,
            direct_damage_value=direct_value,
            confidence_weighted_direct_value=weighted_direct,
            residual_estimated_value=residual_value,
            estimated_damage_value=estimated_value,
            estimated_economic_roi=roi,
            direct_economic_roi=direct_roi,
            attribution_coverage=min(1.0, direct_hp / reported) if reported > 0 else 0.0,
            kill_count=kill_count_by_unit.get(unit.net_id, 0),
            kill_value=kill_value_by_unit.get(unit.net_id, 0),
            kill_participation=kill_count_by_unit.get(unit.net_id, 0) / max(1, len(match.unit_deaths)),
            method="targeted_shot_hp_attribution+match_residual_estimate",
            warnings=tuple(warnings),
        )
    return ROIAnalysis(
        units=results,
        attributions=attributions,
        match_effective_damage_ratio=effective_ratio,
        match_value_per_hp=value_per_hp,
        total_effective_hp_damage=total_hp,
        total_effective_damage_value=total_value,
        uncapped_effective_damage_value=uncapped_value,
        victims_over_cost_count=victims_over_cost,
        config=config,
    )
