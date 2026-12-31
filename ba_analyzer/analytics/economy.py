"""Deployment tempo and reported supply use, with separate evidence clocks."""
from __future__ import annotations

from collections import Counter
import math
from typing import Any

from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord, PlayerRecord
from ba_analyzer.parser.semantic import SemanticParseResult

Row = dict[str, Any]
ARTILLERY = {"Self-Propelled Artillery", "MLRS", "Mortar Carrier", "Ballistic Missile"}
AIR_DEFENSE = {"Long-range SAM", "SHORAD AA", "MANPADS"}


def _complete_sum(values: list[float | None]) -> float | None:
    if not values or None in values:
        return None
    return math.fsum(values)


def _supply(players: list[PlayerRecord], units: list[Row]) -> Row:
    used = _complete_sum([p.supply_used if p.supply_reported else None for p in players])
    received = _complete_sum([p.supply_from_allies for p in players])
    provided = _complete_sum([p.supply_by_allies for p in players])
    consumers = sorted((u for u in units if u["kg"]), key=lambda u: (-u["kg"], u["net_id"]))
    totals = dict.fromkeys(("artillery", "air_defense", "other", "unknown"), 0.0)
    for unit in consumers:
        totals[unit["group"]] += unit["kg"]
    known = math.fsum(totals.values())
    return {
        "reported_kg": used, "from_allies_kg": received, "by_allies_kg": provided,
        "ally_share": received / used if used and received is not None and received <= used else None,
        "groups_kg": totals, "known_kg": known, "missing_units": sum(u["kg"] is None for u in units),
        "difference_kg": used - known if used is not None else None,
        "consumers": [{k: u[k] for k in ("net_id", "group", "kg", "hp_gained", "shots")} for u in consumers],
    }


def _tempo(units: list[Row], boundaries: list[int], end_ms: int, window_ms: int) -> Row:
    timed = [u for u in units if u["ms"] is not None and 0 <= u["ms"] <= end_ms]
    # Bound UI / storage costs even for very long matches.
    step = max(1, math.ceil(end_ms / (180 * 60000))) * 60000
    bins = [0] * max(1, math.ceil(end_ms / step))
    for unit in timed:
        bins[min(unit["ms"] // step, len(bins) - 1)] += unit["points"]
    periods = []
    start = 0
    for end in boundaries + ([end_ms] if not boundaries or boundaries[-1] < end_ms else []):
        # Half-open intervals, with the final instant included in the final period.
        current = [u for u in timed if start <= u["ms"] and (u["ms"] < end or end == end_ms)]
        width = min(window_ms, end - start)
        late = [u for u in current if u["ms"] >= end - width]
        previous = [u for u in current if end - 2 * width <= u["ms"] < end - width]
        active = [u for u in late if u["contact"] is not None
                  and (u["contact"] < end or u["contact"] == end == end_ms)]
        periods.append({
            "start_s": start / 1000, "end_s": end / 1000, "has_marker": end in boundaries,
            "points": sum(u["points"] for u in current), "window_s": width / 1000,
            "window_points": sum(u["points"] for u in late),
            "previous_points": sum(u["points"] for u in previous) if end - start >= 2 * width else None,
            "active_points": sum(u["points"] for u in active),
            "window_units": [{"net_id": u["net_id"], "spawn_s": u["ms"] / 1000, "points": u["points"],
                              "contact_s": u["contact"] / 1000 if u["contact"] is not None else None}
                             for u in sorted(late, key=lambda u: (u["ms"], u["net_id"]))],
        })
        start = end
    return {
        "bin_s": step / 1000, "points_by_bin": bins, "periods": periods,
        "excluded_units": len(units) - len(timed),
        "excluded_points": sum(u["points"] for u in units) - sum(bins),
    }


def settlement_times(match: MatchRecord, semantic: SemanticParseResult,
                     clock: ClockCalibration) -> tuple[int, list[tuple[int, str]], list[int]]:
    """Return battle duration, raw stream markers and candidate battle boundaries in ms."""
    zero = clock.battle_start_stream_ms
    end = round(match.duration_s * 1000)
    if end <= 0:
        end = max(0, (clock.stream_end_ms or zero) - zero)
    markers = sorted(set(semantic.score_updates))
    boundaries = sorted({ms - zero for ms, _ in markers if 0 < ms - zero <= end})
    # More than three updates may indicate another mode or message format.
    if len(boundaries) > 3:
        boundaries = []
    return end, markers, boundaries


def analyze_economy(match: MatchRecord, semantic: SemanticParseResult, clock: ClockCalibration,
                    catalog: StaticCatalog, *, window_s: int = 120) -> Row:
    """Observed 00/51 field 1=13 updates are candidate settlement boundaries only."""
    if not isinstance(window_s, int) or window_s <= 0:
        raise ValueError("Deployment window must be a positive integer number of seconds")
    zero = clock.battle_start_stream_ms
    end, markers, boundaries = settlement_times(match, semantic, clock)
    shots = Counter(shot.shooter_net_id for shot in semantic.shots)
    contacts: dict[int, int] = {}

    def record_contact(net_id: int, ms: int) -> None:
        entity = semantic.entities.get(net_id)
        if entity and ms >= entity.born_stream_ms:
            contacts[net_id] = min(contacts.get(net_id, ms), ms)

    for shot in semantic.shots:
        record_contact(shot.shooter_net_id, shot.stream_time_ms)
    for launch in semantic.launches:
        entity = semantic.entities.get(launch.shooter_net_id)
        if entity and entity.entity_kind == "Unit" and entity.owner_player_id == launch.owner_player_id:
            record_contact(launch.shooter_net_id, launch.stream_time_ms)
            shots[launch.shooter_net_id] += 1
    for damage in semantic.damages:
        record_contact(damage.victim_net_id, damage.stream_time_ms)

    units = []
    for unit in match.units:
        entity = semantic.entities.get(unit.net_id)
        matched = entity and entity.entity_kind == "Unit" and entity.owner_player_id == unit.owner_player_id
        role = catalog.unit_meta(unit.unit_type_id)["role"]
        group = ("artillery" if role in ARTILLERY else "air_defense" if role in AIR_DEFENSE
                 else "other" if role else "unknown")
        hp = sorted(entity.health, key=lambda sample: sample.stream_time_ms) if matched else []
        units.append({
            "net_id": unit.net_id, "owner": unit.owner_player_id, "points": unit.cost,
            "ms": entity.born_stream_ms - zero if matched else None,
            "contact": contacts[unit.net_id] - zero if matched and unit.net_id in contacts else None,
            "kg": unit.supply_consumed if unit.supply_reported else None, "group": group,
            "hp_gained": math.fsum(max(0, b.value - a.value) for a, b in zip(hp, hp[1:])) if len(hp) > 1 else None,
            "shots": shots[unit.net_id] if matched else None,
        })

    def report(players: list[PlayerRecord], selected: list[Row]) -> Row:
        return {"tempo": _tempo(selected, boundaries, end, window_s * 1000),
                "supply": _supply(players, selected)}

    return {
        "score_updates": [{"stream_ms": ms, "battle_s": (ms - zero) / 1000, "payload_hex": raw}
                          for ms, raw in markers],
        "all": report(list(match.players), units),
        "players": {str(p.player_id): report([p], [u for u in units if u["owner"] == p.player_id])
                    for p in match.players},
    }
