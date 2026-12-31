"""Estimate local ground force density from replay unit snapshots."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
from typing import Any

from ba_analyzer.analytics.combat import objective_centers
from ba_analyzer.parser.catalog import StaticCatalog


DEFAULT_RADIUS_M = 600
FORCE_DENSITY_ASSUMPTIONS = (
    "Each surviving unit is located at its latest persisted position. Units without a world position, including those with a parented latest position, are omitted.",
    "Only catalog-identified vehicles and infantry contribute. Values and ratios use known replay deployment costs.",
    "Density uses the full horizontal circle in engine square kilometers. Deployment cost is a proxy for local force presence.",
)
_GROUND_TYPES = {"Vehicle", "Infantry"}
_AIR_TYPES = {"Helicopter", "Plane"}
_AIR_CATEGORIES = {"Air", "Helicopters"}
_TEAMS = (0, 1)


def summarize_force_density(
    rows: Iterable[Mapping[str, Any]],
    units: Iterable[Mapping[str, Any]],
    players: Iterable[Mapping[str, Any]],
    catalog: StaticCatalog,
    *,
    center_x: float,
    center_z: float,
    radius_m: float = DEFAULT_RADIUS_M,
    battle_s: float,
) -> dict[str, Any]:
    """Summarize `positions_at` rows within a circle centered in map coordinates.

    The repository selects one latest world-position row per active unit and
    excludes a unit when its latest position is missing or parented. Raw Unity
    `z` from that row is mapped to `-z` here. No elapsed-time limit is applied
    to the last point because position streams can omit stationary updates.
    """
    if not all(math.isfinite(value) for value in (center_x, center_z, battle_s)):
        raise ValueError("Force density center and battle time must be finite")
    # Multiplication lets even unrepresentable areas take the validation path.
    radius_km = radius_m / 1000
    area_km2 = math.pi * radius_km * radius_km
    if radius_m <= 0 or not math.isfinite(area_km2) or area_km2 == 0:
        raise ValueError("Force density radius must yield a finite, positive area")

    inside = (row for row in rows if row["x"] is not None and row["z"] is not None
              and math.hypot(row["x"] - center_x, -row["z"] - center_z) <= radius_m)
    return _summarize(inside, units, players, catalog, area_km2, battle_s)


def _summarize(rows, units, players, catalog, area_km2, battle_s):
    lifecycle_by_id = {unit["net_id"]: unit for unit in units}
    team_by_player = {player["player_id"]: player["team_id"] for player in players}
    unit_ids = {team: [] for team in _TEAMS}
    cost_points = dict.fromkeys(_TEAMS, 0)
    team_unknown_cost = dict.fromkeys(_TEAMS, 0)
    unknown_type_ids: list[int] = []
    unknown_cost_ids: list[int] = []
    unknown_team_ids: list[int] = []
    meta_by_type: dict[int, dict[str, Any]] = {}

    for row in rows:
        x, z = row["x"], row["z"]
        if x is None or z is None or not (math.isfinite(x) and math.isfinite(z)):
            continue

        net_id = row["net_id"]
        unit = lifecycle_by_id.get(net_id, {})
        unit_type = row["unit_type_id"]
        if unit_type is None:
            unit_type = unit.get("unit_type_id")
        meta = {}
        if unit_type is not None:
            if unit_type not in meta_by_type:
                meta_by_type[unit_type] = catalog.unit_meta(unit_type)
            meta = meta_by_type[unit_type]

        kind = meta.get("type")
        if kind not in _GROUND_TYPES:
            if kind not in _AIR_TYPES and meta.get("category") not in _AIR_CATEGORIES:
                unknown_type_ids.append(net_id)
            continue

        # The parser stores omitted replay cost as zero. Retain coverage gaps
        # without silently replacing them with values from a static patch.
        cost = unit.get("base_cost")
        cost_known = isinstance(cost, int) and cost > 0
        if not cost_known:
            unknown_cost_ids.append(net_id)
        team = team_by_player.get(row["owner_player_id"])
        if team not in _TEAMS:
            unknown_team_ids.append(net_id)
            continue

        unit_ids[team].append(net_id)
        if cost_known:
            cost_points[team] += cost
        else:
            team_unknown_cost[team] += 1

    return {
        "battle_s": battle_s,
        "teams": [
            {
                "team_id": team,
                "unit_net_ids": sorted(unit_ids[team]),
                "unit_count": len(unit_ids[team]),
                "known_cost_points": cost_points[team],
                "density_points_per_km2": cost_points[team] / area_km2,
                "unknown_cost_count": team_unknown_cost[team],
            }
            for team in _TEAMS
        ],
        "alpha_bravo_ratio": cost_points[0] / cost_points[1] if cost_points[1] else None,
        "unknown_type_count": len(unknown_type_ids),
        "unknown_cost_count": len(unknown_cost_ids),
        "unknown_team_count": len(unknown_team_ids),
        "unknown_type_unit_net_ids": sorted(unknown_type_ids),
        "unknown_cost_unit_net_ids": sorted(unknown_cost_ids),
        "unknown_team_unit_net_ids": sorted(unknown_team_ids),
    }


# The same centers as combat.nearest_objective, clipped to the replay's map bounds.
ADVANTAGE_RATIO = 1.5
MIN_HOLD_S = 10
MIN_LOSS_FRACTION = .3
MIN_DECLINE_FRACTION = .5


def _clip(polygon, a, b):
    """Keep points at least as close to a as to b, clipping against their bisector."""
    dx, dz = b[0] - a[0], b[1] - a[1]
    mx, mz = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2

    def side(p):
        return (p[0] - mx) * dx + (p[1] - mz) * dz

    result = []
    for p, q in zip(polygon, polygon[1:] + polygon[:1]):
        u, v = side(p), side(q)
        if u <= 0:
            result.append(p)
        if (u < 0 < v) or (v < 0 < u):
            t = u / (u - v)
            result.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
    return result


def objective_sectors(map_info):
    """Partition the whole BAX rectangle. Ambiguous or invalid geometry disables the estimate."""
    if not map_info:
        return []
    try:
        bounds = map_info["bounds"]
        left, right, top, bottom = (float(bounds[k]) for k in ("xmin", "xmax", "zmin", "zmax"))
        centers = objective_centers(map_info)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError):
        return []
    if (not all(map(math.isfinite, (left, right, top, bottom))) or left >= right or top >= bottom
            or len(centers) != len(map_info.get("objectives", []))
            or len({c[0] for c in centers}) != len(centers)
            or len({c[2:] for c in centers}) != len(centers)
            or any(not (left <= x <= right and top <= z <= bottom) for _, _, x, z in centers)):
        return []
    sectors = []
    for uid, name, x, z in centers:
        polygon = [(left, top), (right, top), (right, bottom), (left, bottom)]
        for other, _, xx, zz in centers:
            if other != uid:
                polygon = _clip(polygon, (x, z), (xx, zz))
        area = abs(sum(p[0] * q[1] - p[1] * q[0]
                       for p, q in zip(polygon, polygon[1:] + polygon[:1]))) / 2_000_000
        if not math.isfinite(area) or area <= 0:
            return []
        sectors.append({"uid": uid, "name": name, "center_x": x, "center_z": z,
                        "outline": polygon, "area_km2": area, "snapshots": [],
                        "loss_points": [0, 0], "loss_ids": [], "contact_ids": []})
    return sectors


def _assess(sector, duration_s):
    before, during, end = sector["snapshots"]
    if any(not s["has_world_positions"] or s["unknown_type_count"] or s["unknown_team_count"]
           or s["unknown_cost_count"] for s in (before, during, end)):
        return {"status": "incomplete"}
    a, b = (team["known_cost_points"] for team in before["teams"])
    if not a or not b:
        return {"status": "one_sided"}
    if max(a, b) < ADVANTAGE_RATIO * min(a, b):
        return {"status": "balanced"}
    strong = 0 if a > b else 1
    weak = 1 - strong
    losses = sector["loss_points"]
    mid = [team["known_cost_points"] for team in during["teams"]]
    after = [team["known_cost_points"] for team in end["teams"]]
    initial = max(a, b)
    decline = 1 - after[strong] / initial
    evidence = {"strong_team": strong, "initial_ratio": max(a, b) / min(a, b),
                "decline": decline, "loss_fraction": losses[strong] / initial}
    status = "no_signal"
    if sector["contact_ids"]:
        if (decline >= MIN_DECLINE_FRACTION and after[strong] < after[weak]
                and losses[strong] >= MIN_LOSS_FRACTION * initial and losses[strong] > losses[weak]):
            status = "collapse"
        elif (duration_s >= MIN_HOLD_S and min(mid) > 0 and after[weak] > 0
              and losses[weak] <= losses[strong]
              and (losses[strong] > losses[weak] or before["owner"] == end["owner"] == weak)):
            status = "holding"
    return {"status": status, **evidence}


def sector_density(map_info, samples, units, players, catalog, engagement, objectives):
    """Per-objective force snapshots, with losses restricted to this slice's ground casualties."""
    sectors = objective_sectors(map_info)
    if not sectors:
        return []
    bounds = map_info["bounds"]

    def locate(x, z):
        if (x is None or z is None or not (bounds["xmin"] <= x <= bounds["xmax"]
                                           and bounds["zmin"] <= z <= bounds["zmax"])):
            return None
        return min(sectors, key=lambda s: (x - s["center_x"]) ** 2 + (z - s["center_z"]) ** 2)

    for phase, battle_s, positions in samples:
        by_zone = {s["uid"]: [] for s in sectors}
        for row in positions:
            zone = locate(row["x"], -row["z"] if row["z"] is not None else None)
            if zone:
                by_zone[zone["uid"]].append(row)
        owners = {}
        for event in objectives:
            if event["battle_s"] is not None and event["battle_s"] <= battle_s:
                owners[event["zone_id"]] = event["owner_team"] if event["taken"] else None
        for s in sectors:
            rows = by_zone[s["uid"]]
            summary = _summarize(rows, units, players, catalog, s["area_km2"], battle_s)
            s["snapshots"].append({**summary, "phase": phase, "has_world_positions": bool(positions),
                                   "owner": owners.get(s["uid"])})
    ground = {u["net_id"] for u in units if catalog.units.get(u["unit_type_id"], {}).get("type") in _GROUND_TYPES}
    dead = set()
    for event in engagement["events"]:
        victim = event["victim_net_id"]
        team = event["victim_team"]
        if event["event_type"] not in ("death", "damage") or victim not in ground or team not in _TEAMS:
            continue
        zone = locate(event["map_x"], event["map_z"])
        if zone is None:
            continue
        zone["contact_ids"].append(event["event_id"])
        if event["event_type"] == "death" and victim not in dead:
            dead.add(victim)
            zone["loss_points"][team] += event["victim_cost"]
            zone["loss_ids"].append(event["event_id"])
    primary = locate(engagement["center_x"], engagement["center_z"])
    for sector in sectors:
        sector["assessment"] = _assess(sector, engagement["end_s"] - engagement["start_s"])
        sector["primary"] = sector is primary
    sectors.sort(key=lambda s: (not s["primary"], -len(s["contact_ids"]), s["uid"]))
    return sectors
