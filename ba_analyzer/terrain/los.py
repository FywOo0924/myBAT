"""Static 2.5D line-of-sight estimates in replay scene coordinates."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .loader import TerrainModel


@dataclass(frozen=True)
class LOSResult:
    status: str
    distance_m: float
    forest_m: float | None = None
    blocker: str | None = None
    blocked_at_m: float | None = None
    effective_distance_m: float | None = None
    reason: str | None = None

    def as_dict(self) -> dict:
        return self.__dict__


def estimate_los(
    terrain: TerrainModel | None,
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    observer_height_m: float,
    target_height_m: float,
    observer_world_y: float | None = None,
    target_world_y: float | None = None,
    forest_canopy_m: float = 15.0,
    forest_free_m: float = 21.0,
    forest_close_m: float = 45.0,
    forest_opacity: float = 0.75,
    terrain_clearance_m: float = 1.0,
    endpoint_clearance_m: float = 8.0,
) -> LOSResult:
    """Estimate a ray and effective range using a static terrain bake.

    World Y is optional and intended for airborne replay positions. Eye and
    target heights are otherwise measured above the local terrain surface.
    Forest adds range cost under the canopy. A missing layer leaves a ray
    unknown unless an available layer already supplies a modeled obstruction.
    """
    distance = math.dist(start, end)
    if terrain is None:
        return LOSResult("unknown", distance, reason="terrain_unavailable")

    import numpy as np

    ground_start, ground_end = terrain.height_at(*start), terrain.height_at(*end)
    if ground_start is None or ground_end is None:
        return LOSResult("unknown", distance, reason="outside_terrain")
    start_y = ground_start + observer_height_m if observer_world_y is None else observer_world_y
    end_y = ground_end + target_height_m if target_world_y is None else target_world_y
    if not math.isfinite(start_y) or not math.isfinite(end_y):
        return LOSResult("unknown", distance, reason="unresolved_height")
    ray_length = math.hypot(distance, end_y - start_y)

    # Equal, midpoint-centered intervals account for the final fractional cell.
    steps = max(1, math.ceil(distance / min(terrain.sample_step_m, 3.0)))
    fractions = (np.arange(steps, dtype=float) + 0.5) / steps
    x = start[0] + fractions * (end[0] - start[0])
    z = start[1] + fractions * (end[1] - start[1])
    ray_y = start_y + fractions * (end_y - start_y)
    ground = terrain.ground.sample(x, z, interpolate=True)
    if not np.isfinite(ground).all():
        return LOSResult("unknown", distance, reason="terrain_samples_missing")

    forest_m = None
    effective = None
    if terrain.landcover is not None:
        surface = terrain.landcover.sample(x, z, interpolate=False)
        forest_m = float(np.count_nonzero((surface == 2) & (ray_y <= ground + forest_canopy_m))) * ray_length / steps
        effective = ray_length
        if distance > forest_close_m:
            effective += max(0.0, forest_m - forest_free_m) * forest_opacity

    terrain_blocks = ground > ray_y + terrain_clearance_m
    building_blocks = np.zeros(steps, dtype=bool)
    if terrain.structures is not None:
        structures = terrain.structures.sample(x, z, interpolate=False)
        horizontal = fractions * distance
        building_blocks = (
            (structures > 0)
            & (ground + structures > ray_y)
            & (horizontal > endpoint_clearance_m)
            & (horizontal < distance - endpoint_clearance_m)
        )
    blockers = np.flatnonzero(terrain_blocks | building_blocks)
    if len(blockers):
        first = int(blockers[0])
        blocker = "terrain" if terrain_blocks[first] else "structure"
        return LOSResult("blocked", distance, forest_m, blocker, float(fractions[first] * distance), effective)
    if terrain.structures is None or terrain.landcover is None:
        return LOSResult("unknown", distance, forest_m, effective_distance_m=effective, reason="obstacle_layers_unavailable")
    return LOSResult("clear", distance, forest_m, effective_distance_m=effective)
