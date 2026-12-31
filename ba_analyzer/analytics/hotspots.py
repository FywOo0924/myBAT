"""Aggregate observed supply sites on a common replay map grid."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _grid_index(value: Any, cell_m: float) -> int | None:
    if not _finite_number(value):
        return None
    quotient = value / cell_m
    if not math.isfinite(quotient):
        return None
    index = -1 if quotient == 0 and value < 0 else math.floor(quotient)
    return index if math.isfinite((index + 0.5) * cell_m) else None


def supply_hotspots(
    sites: Iterable[Mapping[str, Any]], *, cell_m: float = 250,
) -> dict[str, Any]:
    """Count observed supply sites in engine-meter cells anchored at (0, 0).

    Callers supply BAX coordinates for a single map scene and client version.
    A repeated (fight_id, net_id) adds at most one site and one explosion. If
    valid positions for that entity disagree on the cell, it counts as unlocated.
    Match counts include only matches with a located site in the given scope.
    """
    if not _finite_number(cell_m) or cell_m <= 0:
        raise ValueError("Supply hotspot cell size must be finite and positive")

    grids_by_site: dict[tuple[int, int], set[tuple[int, int]]] = defaultdict(set)
    exploded_sites: set[tuple[int, int]] = set()
    for site in sites:
        site_id = (site["fight_id"], site["net_id"])
        grids = grids_by_site[site_id]
        x = _grid_index(site.get("x"), cell_m)
        z = _grid_index(site.get("map_z"), cell_m)
        if x is not None and z is not None:
            grids.add((x, z))
        if site["exploded"] is True:
            exploded_sites.add(site_id)

    sites_by_grid: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    located_matches: set[int] = set()
    located_count = 0
    for site_id, grids in grids_by_site.items():
        if len(grids) == 1:
            sites_by_grid[next(iter(grids))].append(site_id)
            located_matches.add(site_id[0])
            located_count += 1

    cells = []
    for (x, z), grid_sites in sorted(sites_by_grid.items()):
        fight_ids = sorted({fight_id for fight_id, _ in grid_sites})
        cells.append({
            "center_x": (x + 0.5) * cell_m,
            "center_z": (z + 0.5) * cell_m,
            "site_count": len(grid_sites),
            "match_count": len(fight_ids),
            "explosion_count": sum(site_id in exploded_sites for site_id in grid_sites),
            "fight_ids": fight_ids,
        })
    cells.sort(key=lambda cell: (-cell["match_count"], -cell["site_count"]))
    return {
        "cell_m": cell_m,
        "site_count": located_count,
        "unlocated_count": len(grids_by_site) - located_count,
        "match_count": len(located_matches),
        "cells": cells,
    }
