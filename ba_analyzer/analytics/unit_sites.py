"""Representative replay positions for a local, version-matched map library."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterator
import math
from typing import Any

from ba_analyzer.analytics.economy import ARTILLERY, settlement_times
from ba_analyzer.analytics.logistics import supply_outcome
from ba_analyzer.analytics.hotspots import _grid_index
from ba_analyzer.analytics.roi import ROIAnalysis
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord
from ba_analyzer.parser.semantic import PositionSample, SemanticParseResult

CELL_M = 250
HOLD_RADIUS_M = 30
MIN_HOLD_MS = 60_000
Row = dict[str, Any]


def _cell(point: PositionSample) -> tuple[int, int] | None:
    coords = point.map_xz
    if coords is None:
        return None
    x, z = (_grid_index(v, CELL_M) for v in coords)
    return (x, z) if x is not None and z is not None else None


def _holds(track: list[PositionSample]) -> list[Row]:
    """Keep every qualifying run so later filters can select a different anchor."""
    anchor = None
    runs = []
    for point in track:
        if _cell(point) is None:
            anchor = None
        elif anchor is None or math.hypot(point.x - anchor.x, point.z - anchor.z) > HOLD_RADIUS_M:
            anchor = point
        elif point.stream_time_ms - anchor.stream_time_ms >= MIN_HOLD_MS:
            if not runs or runs[-1]["stream_ms"] != anchor.stream_time_ms:
                runs.append({"stream_ms": anchor.stream_time_ms, "x": anchor.x,
                             "map_z": -anchor.z, "source": "track"})
            runs[-1]["hold_s"] = (point.stream_time_ms - anchor.stream_time_ms) / 1000
    return runs


def _control_timeline(semantic: SemanticParseResult) -> tuple[list[int], list[tuple[int, int] | None]]:
    """Stable replay order resolves changes at the same millisecond."""
    times, scores = [], []
    owners = {}
    for event in sorted(semantic.objectives, key=lambda e: e.stream_time_ms):
        if event.taken:
            owners[event.zone_id] = event.owner_team
        else:
            owners.pop(event.zone_id, None)
        times.append(event.stream_time_ms)
        counts = Counter(owners.values())
        scores.append((counts[0], counts[1]) if len(owners) == counts[0] + counts[1] else None)
    return times, scores


def _representative(events: list[Row]) -> Row:
    if events[0]["source"] == "track":
        return max(events, key=lambda event: event["hold_s"])
    by_cell = defaultdict(list)
    for row in events:
        by_cell[(math.floor(row["x"] / CELL_M), math.floor(row["map_z"] / CELL_M))].append(row)
    # Chronological insertion resolves tied cells by earliest evidence.
    selected = max(by_cell.values(), key=len)
    return {**selected[0], "event_count": len(selected), "total_events": len(events)}


def _atgm_names(catalog: StaticCatalog) -> set[str]:
    # Limit recognition to guided ground ammunition documented on ATGM squads / tank destroyers.
    names = set()
    for unit in catalog.units.values():
        if unit.get("role") not in {"ATGM Infantry", "Tank Destroyer"}:
            continue
        weapons = list(unit.get("weapons", []))
        for mod in unit.get("mods", []):
            for option in mod.get("opts", []):
                weapons.extend(option.get("w") or [])
        for weapon in weapons:
            ranges = weapon.get("r")
            if weapon.get("g") and ranges and ranges[0] > 0 and weapon.get("a"):
                names.add(weapon["a"])
    return names


def analyze_sites(match: MatchRecord, semantic: SemanticParseResult, clock: ClockCalibration,
                  catalog: StaticCatalog, roi: ROIAnalysis) -> Row:
    """Attach context at the evidence time, before choosing one grid per unit and layer."""
    zero = clock.battle_start_stream_ms
    duration, _, boundaries = settlement_times(match, semantic, clock)
    end = zero + duration
    # A marker exactly at the final instant closes the last period.
    starts = [zero + ms for ms in boundaries if ms < duration]
    control_times, scores = _control_timeline(semantic)
    players = {p.player_id: p for p in match.players}
    counts = Counter()
    sites, supplies = [], []

    def with_context(owner: int, ms: int) -> Row:
        player = players.get(owner)
        team = player.team_id if player else None
        rating = player.elo_before if player and not player.is_bot else None
        phase = 1 + bisect_right(starts, ms)
        idx = bisect_right(control_times, ms) - 1
        score = scores[idx] if idx >= 0 else None
        control = "unknown"
        if score is not None and team in (0, 1):
            delta = score[team] - score[1 - team]
            control = "leading" if delta > 0 else "trailing" if delta < 0 else "even"
        return {"battle_s": clock.battle_time_s(ms), "team_id": team,
                "elo_before": rating if rating is not None and math.isfinite(rating) else None,
                "phase": phase if boundaries and phase <= 3 and zero <= ms <= end else 0,
                "control": control, "objectives": score}

    for pile in semantic.entities.values():
        if pile.entity_kind != "Supply":
            continue
        points = {p.stream_time_ms: p for p in pile.positions
                  if pile.born_stream_ms <= p.stream_time_ms
                  and (pile.end_stream_ms is None or p.stream_time_ms <= pile.end_stream_ms)}
        first = next((points[t] for t in sorted(points) if _cell(points[t]) is not None), None)
        if first is None:
            counts["unlocated_supply"] += 1
            continue
        outcome = supply_outcome({"born_stream_ms": pile.born_stream_ms, "end_stream_ms": pile.end_stream_ms,
                                  "removal_reason_hex": pile.removal_reason.hex() if pile.removal_reason else None})
        supplies.append({"kind": "supply", "source": "supply", "fight_id": match.fight_id,
                         "net_id": pile.net_id, "unit_name": "补给堆", "outcome": outcome,
                         "stream_ms": first.stream_time_ms, "x": first.x, "map_z": -first.z,
                         **with_context(pile.owner_player_id, first.stream_time_ms)})

    report = {"sites": sites, "supplies": supplies, "diagnostics": counts}
    if not catalog.units or not catalog.ammo:
        counts["catalog_unavailable"] += 1
        return report
    atgm = _atgm_names(catalog)
    evidence = defaultdict(list)
    for idx, shot in enumerate(semantic.shots):
        evidence[shot.shooter_net_id].append((shot.stream_time_ms, "shot", idx, shot.ammo_id))
    fired = set(evidence)
    seen = set()
    for launch in semantic.launches:
        fired.add(launch.shooter_net_id)
        source = semantic.entities.get(launch.shooter_net_id)
        if not source or source.entity_kind != "Unit" or source.owner_player_id != launch.owner_player_id:
            counts["unverified_source"] += 1
            continue
        if launch.missile_net_id in seen:
            counts["duplicate_launch"] += 1
            continue
        seen.add(launch.missile_net_id)
        evidence[launch.shooter_net_id].append(
            (launch.stream_time_ms, "missile", launch.missile_net_id, launch.ammo_id))

    for unit in match.units:
        net_id = unit.net_id
        entity = semantic.entities.get(net_id)
        if not entity or entity.entity_kind != "Unit" or entity.owner_player_id != unit.owner_player_id:
            counts["unmatched_unit"] += 1
            continue
        meta = catalog.unit_meta(unit.unit_type_id)
        role = meta["role"]
        if not role:
            counts["missing_role"] += 1
            continue
        if meta["type"] not in {"Vehicle", "Infantry"}:
            continue
        recon = (role in {"Recon Infantry", "Snipers"} and net_id not in fired
                 and unit.combat_totals_known and not unit.killed_count and not unit.damage_dealt)
        if not recon and not evidence[net_id]:
            continue
        stop = end + 1
        if entity.end_stream_ms is not None:
            stop = min(stop, entity.end_stream_ms)
        if unit.death_time_unix is not None and clock.fight_start_unix is not None:
            stop = min(stop, clock.unix_to_stream_ms(unit.death_time_unix))
        # Last sample wins at a repeated timestamp, including local/invalid transitions.
        points = {p.stream_time_ms: p for p in entity.positions
                  if max(zero, entity.born_stream_ms) <= p.stream_time_ms < stop}
        times = sorted(points)
        groups = defaultdict(list)
        if recon:
            holds = _holds([points[ms] for ms in times])
            if holds:
                groups["recon"].extend(holds)
            else:
                counts["no_observed_hold"] += 1
        for ms, source, event_id, ammo_id in sorted(evidence[net_id]):
            ammo = catalog.ammo.get(ammo_id)
            if not ammo:
                counts["missing_ammo"] += 1
                continue
            if role == "Long-range SAM" and ammo["kind"] == "missile":
                layer = "sam"
            elif role in ARTILLERY and (ammo["kind"] == "indirect" or source == "missile"):
                layer = "artillery"
            elif ammo["kind"] == "missile" and ammo["name"] in atgm:
                layer = "atgm"
            else:
                continue
            idx = bisect_right(times, ms) - 1
            if idx < 0 or ms >= stop or _cell(points[times[idx]]) is None:
                counts["unlocated_or_outside_life"] += 1
                continue
            pos = points[times[idx]]
            groups[layer].append({"stream_ms": ms, "x": pos.x, "map_z": -pos.z,
                                  "source": source, "event_id": event_id, "ammo_id": ammo_id,
                                  "ammo_name": ammo["name"], "position_age_ms": ms - times[idx]})

        for layer, events in groups.items():
            for row in events:
                row.update(with_context(unit.owner_player_id, row["stream_ms"]))
            site = {**_representative(events), "kind": layer, "fight_id": match.fight_id,
                    "net_id": net_id, "unit_name": meta["name"],
                    "outcome": unit.remove_reason, "kill_value": roi.units[net_id].kill_value}
            if len(events) > 1:
                site["observations"] = events
            sites.append(site)
    return report


def matching_observations(report: Row, kind: str, team: int | None, *,
                          phase: int | None = None, control: str | None = None,
                          elo_min: float | None = None, elo_max: float | None = None,
                          elo_unknown: bool = False) -> Iterator[tuple[Row, list[Row]]]:
    """Keep all matching positions for a unit until the spatial query is known."""
    for site in report["supplies" if kind == "supply" else "sites"]:
        if site["kind"] != kind or (team is not None and site["team_id"] != team):
            continue
        rating = site["elo_before"]
        if (elo_unknown and rating is not None
                or elo_min is not None and (rating is None or rating < elo_min)
                or elo_max is not None and (rating is None or rating >= elo_max)):
            continue
        candidates = [event for event in site.get("observations", [site])
                      if (phase is None or event["phase"] == phase)
                      and (control is None or event["control"] == control)]
        if not candidates:
            continue
        yield site, candidates


def unit_hotspots(reports: list[Row], kind: str, team: int | None = None, *,
                  phase: int | None = None, control: str | None = None,
                  elo_min: float | None = None, elo_max: float | None = None,
                  elo_unknown: bool = False) -> Row:
    """Filter observations before counting a unit once per layer."""
    cells = defaultdict(list)
    diagnostics = Counter()
    matched = set()
    for report in reports:
        diagnostics.update(report["diagnostics"])
        for site, candidates in matching_observations(
            report, kind, team, phase=phase, control=control,
            elo_min=elo_min, elo_max=elo_max, elo_unknown=elo_unknown,
        ):
            row = site.copy()
            if row.pop("observations", None):
                row.update(_representative(candidates))
            matched.add(row["fight_id"])
            cells[(math.floor(row["x"] / CELL_M), math.floor(row["map_z"] / CELL_M))].append(row)
    rows = []
    for (x, z), sites in sorted(cells.items()):
        matches = {s["fight_id"] for s in sites}
        outcomes = Counter(s["outcome"] for s in sites)
        stats = {"explosion_count": outcomes["exploded"]} if kind == "supply" else {
            "survived": outcomes["survived"], "refunded": outcomes["refunded"], "killed": outcomes["killed"],
            "survival_rate": outcomes["survived"] / len(sites),
            "kill_value": sum(s["kill_value"] for s in sites),
        }
        rows.append({
            "center_x": (x + .5) * CELL_M, "center_z": (z + .5) * CELL_M,
            "site_count": len(sites), "match_count": len(matches),
            **stats,
            "evidence": sorted(sites, key=lambda s: (s["fight_id"], s["battle_s"], s["net_id"])),
        })
    rows.sort(key=lambda c: (-c["match_count"], -c["site_count"]))
    return {"kind": kind, "team": team, "cell_m": CELL_M, "cells": rows,
            "site_count": sum(r["site_count"] for r in rows), "match_count": len(reports),
            "matched_match_count": len(matched), "diagnostics": dict(diagnostics)}
