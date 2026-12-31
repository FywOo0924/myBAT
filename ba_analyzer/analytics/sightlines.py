"""Reverse lookup against recorded game positions. No attribution of damage or spotting."""
from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
import math
from typing import Any

from ba_analyzer.analytics.frontline import unit_configuration
from ba_analyzer.analytics.unit_sites import CELL_M, matching_observations
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.terrain.loader import TerrainModel
from ba_analyzer.terrain.los import estimate_los

Row = dict[str, Any]
TARGET_HEIGHT_M = 1.6
MAX_SITES = 20
MAX_GUNS = 5


def _positive(value: Any) -> bool:
    return isinstance(value, (float, int)) and math.isfinite(value) and value > 0


def _range(weapons: list, ammo_name: str, guided: bool) -> tuple[float, float] | None:
    ranges = set()
    for weapon in weapons:
        if weapon.get("a") != ammo_name or (guided and not weapon.get("g")):
            continue
        radius = weapon.get("r")
        minimum = weapon.get("min")
        if (radius and _positive(radius[0]) and (minimum == 0 or _positive(minimum))
                and minimum <= radius[0]):
            ranges.add((minimum, radius[0]))
    return ranges.pop() if len(ranges) == 1 else None


def _grid(row: Row) -> tuple[int, int]:
    return math.floor(row["x"] / CELL_M), math.floor(row["map_z"] / CELL_M)


def _sample(rows: list[Row]) -> Row:
    """Use an actual observed point, never the cell center. Count each unit only once."""
    first = min(rows, key=lambda r: (r["distance_m"], r["fight_id"], r["stream_ms"], r["net_id"]))
    return {**first, "match_count": len({r["fight_id"] for r in rows}),
            "unit_count": len({(r["fight_id"], r["net_id"]) for r in rows})}


def _rank(row: Row) -> tuple:
    return (-row["match_count"], -row["unit_count"], row["distance_m"], row["x"], row["map_z"])


def _gun_options(guns: list[Row], target: Row) -> list[Row]:
    grids = defaultdict(list)
    for gun in guns:
        distance = math.hypot(target["x"] - gun["x"], target["map_z"] - gun["map_z"])
        if gun["min_m"] <= distance <= gun["max_m"] and distance > 0:
            seconds = distance / gun["speed_m_s"] if gun["speed_m_s"] else None
            grids[_grid(gun)].append({**gun, "distance_m": distance, "flight_s": seconds})
    return sorted((_sample(rows) for rows in grids.values()), key=_rank)


def reverse_sightlines(reports: list[Row], catalog: StaticCatalog, terrain: TerrainModel | None,
                       target: tuple[float, float], team: int, **filters: Any) -> Row:
    """Look for opposing ATGM/recon candidates and friendly historical indirect-fire sites."""
    if team not in (0, 1) or not all(math.isfinite(v) for v in target):
        raise ValueError("Invalid map point or team")
    counts = Counter()
    groups = defaultdict(list)
    guns = []

    @lru_cache(maxsize=4096)
    def trace(x: float, z: float, eye: float):
        return estimate_los(terrain, (x, z), target, observer_height_m=eye,
                            target_height_m=TARGET_HEIGHT_M)

    for report in reports:
        for kind in ("atgm", "recon", "artillery"):
            # The conditions describe opponents. Friendly positions use the full local library.
            friendly = kind == "artillery"
            side = team if friendly else 1 - team
            for site, events in matching_observations(report, kind, side, **({} if friendly else filters)):
                typ, options = report["loadouts"].get(site["net_id"], (None, ()))
                unit = catalog.units.get(typ, {})
                vision, weapons = unit_configuration(unit, options)
                eye = max(1.6, unit["h"]) if _positive(unit.get("h")) else 1.6
                seen = set()
                for event in events:
                    ammo_id = event.get("ammo_id")
                    key = (event["x"], event["map_z"], ammo_id)
                    if key in seen:
                        continue
                    seen.add(key)
                    ammo = catalog.ammo.get(ammo_id, {})
                    if friendly and (ammo.get("kind") != "indirect" or not _positive(ammo.get("aoe"))):
                        counts["unsupported_ammo"] += 1
                        continue
                    limits = None
                    if kind == "recon":
                        if vision and _positive(vision[0]):
                            limits = (0, vision[0])
                    elif ammo.get("name") and ammo["name"] == event.get("ammo_name"):
                        limits = _range(weapons or [], ammo["name"], kind == "atgm")
                    if limits is None:
                        counts["range_unknown"] += 1
                        continue
                    row = {**event, "fight_id": site["fight_id"], "net_id": site["net_id"],
                           "unit_name": site["unit_name"], "kind": kind,
                           "min_m": limits[0], "max_m": limits[1]}
                    if friendly:
                        speed = ammo.get("speed")
                        guns.append({**row, "speed_m_s": speed if _positive(speed) else None})
                        continue
                    x, z = event["x"], event["map_z"]
                    distance = math.dist((x, z), target)
                    if not limits[0] <= distance <= limits[1] or distance == 0:
                        counts["outside_range"] += 1
                        continue
                    ray = trace(x, z, eye)
                    if ray.status == "blocked":
                        counts[f"{ray.blocker}_blocked"] += 1
                        continue
                    if kind == "recon" and ray.effective_distance_m is not None and ray.effective_distance_m > limits[1]:
                        counts["vision_exceeded"] += 1
                        continue
                    groups[kind, ray.status, _grid(row)].append({
                        **row, "distance_m": distance, "observer_height_m": eye, "los": ray.as_dict(),
                    })

    candidates = sorted((_sample(rows) for rows in groups.values()),
                        key=lambda r: (r["los"]["status"] != "clear", *_rank(r)))
    for row in candidates[:MAX_SITES]:
        options = _gun_options(guns, row)
        row["gun_cell_count"] = len(options)
        row["guns"] = options[:MAX_GUNS]
        row["structure_height_m"] = None
        if terrain is not None and terrain.structures is not None:
            height = float(terrain.structures.sample(row["x"], row["map_z"], interpolate=False))
            if math.isfinite(height):
                row["structure_height_m"] = height
    return {"x": target[0], "map_z": target[1], "team": team, "match_count": len(reports),
            "terrain": terrain.diagnostics()["status"] if terrain else "unavailable",
            "cell_m": CELL_M, "target_height_m": TARGET_HEIGHT_M,
            "candidate_count": len(candidates), "candidates": candidates[:MAX_SITES],
            "diagnostics": dict(counts)}
