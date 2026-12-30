"""Unit lifetime and conservative zero-value-death heuristics (feature 3.3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from ba_analyzer.parser.model_parser import UnitRecord


@dataclass(frozen=True)
class ZeroValueDeathRule:
    """Configurable rule; thresholds are heuristics, not game facts."""

    min_cost: int = 150
    max_survival_s: float = 45.0
    max_damage_dealt: float = 1e-6
    max_kills: int = 0


def is_zero_value_death(unit: UnitRecord, rule: ZeroValueDeathRule = ZeroValueDeathRule()) -> bool:
    lifetime = unit.survival_s
    return bool(
        unit.combat_totals_known
        and unit.remove_reason == "killed"
        and lifetime is not None
        and 0 <= lifetime <= rule.max_survival_s
        and unit.cost >= rule.min_cost
        and unit.damage_dealt <= rule.max_damage_dealt
        and unit.killed_count <= rule.max_kills
    )


def find_zero_value_deaths(
    units: Iterable[UnitRecord],
    *,
    player_id: int | None = None,
    rule: ZeroValueDeathRule = ZeroValueDeathRule(),
) -> tuple[UnitRecord, ...]:
    return tuple(
        unit
        for unit in units
        if (player_id is None or unit.owner_player_id == player_id)
        and is_zero_value_death(unit, rule)
    )


def survival_histogram(units: Iterable[UnitRecord]) -> dict[int, dict[str, int]]:
    """Build per-unit-type lifetime bins for the first survival-curve UI."""
    edges = ((0, 30), (30, 60), (60, 120), (120, 300), (300, 600))
    labels = ["0-30s", "30-60s", "60-120s", "120-300s", "300-600s", "600s+", "survived", "refunded", "unknown"]
    result: dict[int, dict[str, int]] = {}
    for unit in units:
        row = result.setdefault(unit.unit_type_id, {label: 0 for label in labels})
        lifetime = unit.survival_s
        if unit.remove_reason != "killed" or lifetime is None:
            row[unit.remove_reason if unit.remove_reason != "killed" else "unknown"] += 1
            continue
        for (low, high), label in zip(edges, labels):
            if low <= lifetime < high:
                row[label] += 1
                break
        else:
            row["600s+"] += 1
    return result
