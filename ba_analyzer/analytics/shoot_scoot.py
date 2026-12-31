"""Retrospective artillery movement and loss evidence in game replays."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import math
from statistics import median
from typing import Any

from ba_analyzer.analytics.economy import ARTILLERY
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord
from ba_analyzer.parser.semantic import PositionSample, SemanticParseResult

Row = dict[str, Any]


@dataclass(frozen=True)
class ScootConfig:
    salvo_gap_ms: int = 12_000
    exit_m: float = 30
    deadline_ms: int = 15_000
    death_position_max_age_ms: int = 10_000

    def __post_init__(self):
        if not all(math.isfinite(v) and v > 0 for v in asdict(self).values()):
            raise ValueError("Artillery thresholds must be finite and positive")


def _point(p: PositionSample | None) -> tuple[float, float] | None:
    xy = p.map_xz if p else None
    return xy if xy and all(map(math.isfinite, xy)) else None


def _summary(rows: list[Row]) -> Row:
    quick = sum(r["grade"] == "timely" for r in rows)
    late = sum(r["grade"] == "late" for r in rows)
    moves = [r["exit_s"] for r in rows if r["exit_s"] is not None]
    losses = sum(r["stationary_counter"] for r in rows)
    killed = sum(r["outcome"] == "killed" for r in rows)
    counter = sum(r["enemy_artillery_kill"] for r in rows)
    return {
        "salvos": len(rows), "rounds": sum(r["rounds"] for r in rows),
        "units": len({r["net_id"] for r in rows}), "timely": quick, "late": late,
        "unknown": len(rows) - quick - late,
        "score": 100 * quick / (quick + late) if quick + late else None,
        "moved": len(moves), "median_exit_s": median(moves) if moves else None,
        "killed": killed, "enemy_artillery_kills": counter,
        "enemy_artillery_share": counter / killed if killed else None,
        "stationary_counter": losses, "stationary_counter_rate": losses / late if late else None,
    }


def analyze_scoot(match: MatchRecord, semantic: SemanticParseResult, clock: ClockCalibration,
                  catalog: StaticCatalog, config: ScootConfig = ScootConfig()) -> Row:
    """Follow each salvo until the first observed exit, next salvo or lifecycle boundary."""
    zero = clock.battle_start_stream_ms
    end = zero + round(match.duration_s * 1000) if match.duration_s > 0 else clock.stream_end_ms
    if end is None or not catalog.units or not catalog.ammo:
        return {"status": "unavailable", "salvos": []}
    units = {u.net_id: u for u in match.units}
    teams = {p.player_id: p.team_id for p in match.players}
    roles = {n: catalog.unit_meta(u.unit_type_id)["role"] for n, u in units.items()}
    guns = {n for n, role in roles.items() if role in ARTILLERY}
    kills = defaultdict(set)
    for death in match.unit_deaths:
        kills[death.victim_net_id].add(death.killer_net_id)
    diagnostics = Counter()
    fire = defaultdict(list)
    for idx, shot in enumerate(semantic.shots):
        if shot.shooter_net_id not in guns:
            continue
        ammo = catalog.ammo.get(shot.ammo_id)
        if not ammo:
            diagnostics["unknown_ammo"] += 1
        elif ammo["kind"] == "indirect":
            fire[shot.shooter_net_id].append((shot.stream_time_ms, f"shot:{idx:06d}", shot.ammo_id))
    seen = set()
    for launch in semantic.launches:
        n = launch.shooter_net_id
        if n not in guns:
            continue
        if launch.owner_player_id != units[n].owner_player_id:
            diagnostics["unverified_launch"] += 1
        elif launch.missile_net_id in seen:
            diagnostics["duplicate_launch"] += 1
        else:
            seen.add(launch.missile_net_id)
            fire[n].append((launch.stream_time_ms, f"missile:{launch.missile_net_id}", launch.ammo_id))

    rows = []
    for n, events in fire.items():
        unit = units[n]
        entity = semantic.entities.get(n)
        if not entity or entity.entity_kind != "Unit" or entity.owner_player_id != unit.owner_player_id:
            diagnostics["unmatched_shots"] += len(events)
            continue
        owner = unit.owner_player_id
        team = teams.get(owner)
        death_ms = (clock.unix_to_stream_ms(unit.death_time_unix)
                    if unit.remove_reason == "killed" and clock.fight_start_unix is not None else None)
        stop = end
        reason = "end"
        if entity.end_stream_ms is not None and entity.end_stream_ms <= stop:
            stop = entity.end_stream_ms
            reason = "refund" if unit.was_refunded else "removed"
        if death_ms is not None and death_ms <= end:
            stop = min(stop, death_ms)
            reason = "killed"
        start = max(zero, entity.born_stream_ms)
        points = {p.stream_time_ms: p for p in entity.positions if start <= p.stream_time_ms <= stop}
        times = sorted(points)
        bursts = []
        for ms, event_id, ammo_id in sorted(events):
            if ms < start or ms > stop or (ms == stop and reason != "end"):
                diagnostics["outside_life"] += 1
                continue
            i = bisect_right(times, ms) - 1
            origin = _point(points[times[i]]) if i >= 0 else None
            if not bursts or ms - bursts[-1][-1][0] > config.salvo_gap_ms:
                bursts.append([])
            bursts[-1].append((ms, event_id, ammo_id, origin, ms - times[i] if i >= 0 else None))

        for j, burst in enumerate(bursts):
            ms, _, _, origin, age = burst[-1]
            final = j == len(bursts) - 1
            limit = stop if final else bursts[j+1][0][0]
            outcome = reason if final else "next_salvo"
            last_inside = ms
            exit_ms = exit_point = None
            uninterrupted = origin is not None
            if origin is not None:
                for t in times[bisect_right(times, ms):bisect_right(times, limit)]:
                    xy = _point(points[t])
                    if xy is None:
                        uninterrupted = False
                        break
                    if math.dist(xy, origin) >= config.exit_m:
                        exit_ms, exit_point = t, xy
                        break
                    last_inside = t
            else:
                diagnostics["missing_origin"] += 1
            if not uninterrupted:
                diagnostics["track_unresolved"] += 1
            grade = "unknown"
            if exit_ms is not None and exit_ms - ms <= config.deadline_ms:
                grade = "timely"
            elif last_inside - ms >= config.deadline_ms:
                grade = "late"
            killed = outcome == "killed"
            killer_id = next(iter(kills[n])) if killed and len(kills[n]) == 1 else None
            killer = units.get(killer_id)
            killer_team = teams.get(killer.owner_player_id) if killer else None
            counter = (team in (0, 1) and killer_team == 1 - team and roles.get(killer_id) in ARTILLERY)
            fresh = killed and death_ms - last_inside <= config.death_position_max_age_ms
            stationary_counter = bool(counter and grade == "late" and exit_ms is None and uninterrupted and fresh)
            rows.append({
                "net_id": n, "owner_player_id": owner, "team_id": team, "role": roles[n],
                "unit_name": catalog.unit_name(unit.unit_type_id), "salvo": j + 1,
                "start_s": clock.battle_time_s(burst[0][0]), "last_s": clock.battle_time_s(ms),
                "rounds": len(burst), "event_ids": [e[1] for e in burst],
                "ammo": sorted({catalog.ammo_name(e[2]) for e in burst}),
                "position_age_ms": age, "origin": origin, "exit_point": exit_point,
                "exit_s": (exit_ms - ms) / 1000 if exit_ms is not None else None,
                "held_s": (last_inside - ms) / 1000 if origin else None,
                "track_interrupted": not uninterrupted, "grade": grade, "outcome": outcome,
                "until_s": clock.battle_time_s(limit), "death_s": clock.battle_time_s(death_ms) if killed else None,
                "killer_net_id": killer_id, "killer_team": killer_team,
                "killer_name": catalog.unit_name(killer.unit_type_id) if killer else None,
                "killer_role": roles.get(killer_id), "enemy_artillery_kill": counter,
                "stationary_counter": stationary_counter,
            })
    rows.sort(key=lambda r: (r["last_s"], r["net_id"]))
    return {"status": "ready", "config": asdict(config), "salvos": rows, "all": _summary(rows),
            "players": {str(p.player_id): _summary([r for r in rows if r["owner_player_id"] == p.player_id])
                        for p in match.players},
            "diagnostics": dict(diagnostics)}
