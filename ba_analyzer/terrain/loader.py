"""Load the cached ba-sandbox line-of-sight bake and coarse BAX fallback."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any
import urllib.request

from .maps import MapAsset, MapLibrary, _atomic_write, fetch_github_file, normalize_scene
from .navigation_assets import SANDBOX_REPOSITORY


@dataclass(frozen=True)
class TerrainGrid:
    """Grid with north-first rows in BAX scene coordinates."""

    data: Any
    origin_x: float
    origin_z: float
    step_m: float
    centered: bool = True

    def __post_init__(self) -> None:
        if self.data.ndim != 2 or min(self.data.shape) < 1:
            raise ValueError("Terrain raster must be a nonempty two-dimensional grid")
        if not all(math.isfinite(value) for value in (self.origin_x, self.origin_z, self.step_m)) or self.step_m <= 0:
            raise ValueError("Terrain grid origin and positive step must be finite")

    def sample(self, x: Any, z: Any, *, interpolate: bool) -> Any:
        import numpy as np

        width, height = self.data.shape[1], self.data.shape[0]
        columns = (x - self.origin_x) / self.step_m
        rows = (z - self.origin_z) / self.step_m
        max_column = width if self.centered else width - 1
        max_row = height if self.centered else height - 1
        valid = (0 <= columns) & (columns <= max_column) & (0 <= rows) & (rows <= max_row)
        columns = np.where(valid, columns, 0.0)
        rows = np.where(valid, rows, 0.0)
        if interpolate:
            offset = 0.5 if self.centered else 0.0
            columns = np.clip(columns - offset, 0, width - 1)
            rows = np.clip(rows - offset, 0, height - 1)
        left = np.minimum(columns.astype(int), width - 1)
        top = np.minimum(rows.astype(int), height - 1)
        if not interpolate:
            return np.where(valid, self.data[top, left], np.nan)
        right = np.minimum(left + 1, width - 1)
        bottom = np.minimum(top + 1, height - 1)
        dx = columns - left
        dz = rows - top
        values = (
            (1 - dz) * ((1 - dx) * self.data[top, left] + dx * self.data[top, right])
            + dz * ((1 - dx) * self.data[bottom, left] + dx * self.data[bottom, right])
        )
        return np.where(valid, values, np.nan)


@dataclass(frozen=True)
class TerrainModel:
    ground: TerrainGrid
    landcover: TerrainGrid | None = None
    structures: TerrainGrid | None = None
    source: str = "local"
    objectives: tuple[tuple[str, float, float], ...] = ()
    asset_fingerprints: dict[str, str] | None = None

    @property
    def sample_step_m(self) -> float:
        return min(grid.step_m for grid in (self.ground, self.landcover, self.structures) if grid is not None)

    def height_at(self, x: float, z: float) -> float | None:
        grid = self.ground
        height, width = grid.data.shape
        column = (x - grid.origin_x) / grid.step_m
        row = (z - grid.origin_z) / grid.step_m
        offset = 0.5 if grid.centered else 0.0
        if not (0 <= column <= width - 1 + 2 * offset and 0 <= row <= height - 1 + 2 * offset):
            return None
        column = min(max(column - offset, 0.0), width - 1)
        row = min(max(row - offset, 0.0), height - 1)
        left, top = int(column), int(row)
        right, bottom = min(left + 1, width - 1), min(top + 1, height - 1)
        dx, dz = column - left, row - top
        value = (
            (1 - dz) * ((1 - dx) * float(grid.data[top, left]) + dx * float(grid.data[top, right]))
            + dz * ((1 - dx) * float(grid.data[bottom, left]) + dx * float(grid.data[bottom, right]))
        )
        return value if math.isfinite(value) else None

    def nearest_road(self, x: float, z: float, radius_m: float) -> tuple[float, float] | None:
        """Find the nearest road-class cell within the search radius."""
        if self.landcover is None:
            return None
        import numpy as np

        grid = self.landcover
        rows, columns = grid.data.shape
        step = grid.step_m
        left = max(0, math.floor((x - radius_m - grid.origin_x) / step))
        right = min(columns, math.ceil((x + radius_m - grid.origin_x) / step))
        top = max(0, math.floor((z - radius_m - grid.origin_z) / step))
        bottom = min(rows, math.ceil((z + radius_m - grid.origin_z) / step))
        if left >= right or top >= bottom:
            return None
        dy, dx = np.nonzero(grid.data[top:bottom, left:right] == 3)
        if dx.size == 0:
            return None
        xs = grid.origin_x + (left + dx + 0.5) * step
        zs = grid.origin_z + (top + dy + 0.5) * step
        distances = (xs - x) ** 2 + (zs - z) ** 2
        index = int(np.argmin(distances))
        return (float(xs[index]), float(zs[index])) if distances[index] <= radius_m ** 2 else None

    def diagnostics(self) -> dict[str, Any]:
        return {
            "status": "ready" if self.landcover is not None and self.structures is not None else "partial",
            "source": self.source,
            "ground_step_m": self.ground.step_m,
            "landcover": self.landcover is not None,
            "structures": self.structures is not None,
            "asset_fingerprints": self.asset_fingerprints or {},
        }


def _fingerprints(files: tuple[Path, ...]) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files if path.is_file()}


def _raster_shape(info: dict[str, Any], size: tuple[float, float]) -> tuple[int, int, float]:
    width, height, step = int(info["w"]), int(info["h"]), float(info["px"])
    if min(width, height, step) <= 0 or not math.isfinite(step):
        raise ValueError("Invalid raster dimensions")
    if abs(width * step - size[0]) > step or abs(height * step - size[1]) > step:
        raise ValueError("Terrain raster dimensions do not match map size")
    return width, height, step


def _read_png(path: Path, size: tuple[int, int], mode: str):
    import numpy as np
    from PIL import Image

    with Image.open(path) as image:
        if image.size != size:
            raise ValueError(f"{path.name} dimensions do not match cached map metadata")
        if mode == "L":
            if image.mode in {"P", "L"}:
                return np.asarray(image, dtype=np.uint8)
            return np.asarray(image.convert("RGB"), dtype=np.uint8)[:, :, 0]
        return np.asarray(image.convert(mode), dtype=np.uint8)


def _fetch_raster(path: str) -> bytes:
    try:
        return fetch_github_file(SANDBOX_REPOSITORY, path)
    except ValueError as exc:
        if "did not return a file" not in str(exc):
            raise
    # GitHub's contents API omits base64 for some valid files above 1 MiB.
    max_size = 32 * 1024 * 1024
    request = urllib.request.Request(
        f"https://raw.githubusercontent.com/{SANDBOX_REPOSITORY}/HEAD/{path}",
        headers={"User-Agent": "ba-analyzer/0.1"},
    )
    with urllib.request.urlopen(request, timeout=30.0) as response:
        data = response.read(max_size + 1)
    if len(data) > max_size or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError(f"Invalid terrain PNG from {path}")
    return data


def load_sandbox_terrain(directory: Path, *, scene: str | None = None) -> TerrainModel:
    """Decode R/G as offset centimetres and B as quarter-metre obstacle height."""
    import numpy as np

    info_path = directory / "map.json"
    height_path = directory / "height.png"
    cover_path = directory / "landcover.png"
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
        if scene and info.get("scene") and normalize_scene(str(info["scene"])) != normalize_scene(scene):
            raise ValueError(f"Cached terrain scene mismatch: {info['scene']!r} != {scene!r}")
        map_width, map_height = map(float, info["size"])
        if not all(math.isfinite(value) and value > 0 for value in (map_width, map_height)):
            raise ValueError("Invalid map dimensions")
        size = map_width, map_height
        cols, rows, step = _raster_shape(info["height"], size)
        base = float(info["height"]["base"])
        if not math.isfinite(base):
            raise ValueError("Terrain base must be finite")
        pixels = _read_png(height_path, (cols, rows), "RGBA")
        ground = base + (pixels[:, :, 0].astype(np.float32) * 256 + pixels[:, :, 1]) / 100
        structures = pixels[:, :, 2].astype(np.float32) / 4
        landcover = None
        if cover_path.is_file():
            cover_cols, cover_rows, cover_step = _raster_shape(info["landcover"], size)
            cover = _read_png(cover_path, (cover_cols, cover_rows), "L")
            landcover = TerrainGrid(cover, 0.0, -map_height, cover_step)
        objectives = tuple(
            (str(zone.get("label") or index + 1), float(zone["c"][0]), float(zone["c"][1]) - map_height)
            for index, zone in enumerate(info.get("caps", []))
        )
    except (KeyError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError(f"Invalid cached terrain metadata in {info_path}") from exc
    return TerrainModel(
        TerrainGrid(ground, 0.0, -map_height, step), landcover,
        TerrainGrid(structures, 0.0, -map_height, step), "ba-sandbox_terrain_bake", objectives,
        _fingerprints((info_path, height_path, cover_path)),
    )


def load_bax_terrain(asset: MapAsset) -> TerrainModel:
    """Read the existing BAX decimetre node grid as partial terrain evidence."""
    import numpy as np

    height_path = asset.directory / "terrain-heights.bin"
    info = asset.info.get("heights")
    if not isinstance(info, dict) or not height_path.is_file():
        raise FileNotFoundError(f"No BAX terrain height cache for {asset.scene}")
    try:
        rows, cols = int(info["rows"]), int(info["cols"])
        step, scale = float(info["step"]), float(info["scale"])
        origin_x, origin_z = map(float, info["origin"])
        if min(rows, cols, step, scale) <= 0 or not math.isfinite(scale):
            raise ValueError("Invalid BAX height metadata")
        data = height_path.read_bytes()
        if len(data) != rows * cols * 2:
            raise ValueError("BAX terrain-heights.bin size does not match map metadata")
        ground = np.frombuffer(data, dtype="<i2").reshape((rows, cols)).astype(np.float32) * scale
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError(f"Invalid BAX terrain metadata for {asset.scene}") from exc
    return TerrainModel(
        TerrainGrid(ground, origin_x, origin_z, step, centered=False),
        source="bax_height_grid",
        asset_fingerprints=_fingerprints((asset.directory / "map.json", height_path)),
    )


class TerrainLibrary:
    def __init__(self, root: str | Path = "assets/maps/terrain"):
        self.root = Path(root).expanduser().resolve()

    @property
    def index_path(self) -> Path:
        return self.root / "sandbox-index.json"

    def _sandbox_asset(self, scene: str, *, download: bool) -> TerrainModel:
        if download and not self.index_path.is_file():
            _atomic_write(self.index_path, fetch_github_file(SANDBOX_REPOSITORY, "public/maps/index.json"))
        index = json.loads(self.index_path.read_text(encoding="utf-8"))
        if not isinstance(index, list):
            raise ValueError("Sandbox terrain index must be a list")
        entry = next((
            row for row in index if isinstance(row, dict) and normalize_scene(str(row.get("scene", ""))) == normalize_scene(scene)
        ), None)
        if entry is None:
            raise KeyError(f"No sandbox terrain for {scene!r}")
        slug = str(entry.get("slug", ""))
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise ValueError(f"Unsafe sandbox terrain slug: {slug!r}")
        directory = self.root / slug
        if download:
            for filename in ("map.json", "height.png", "landcover.png"):
                path = directory / filename
                if not path.is_file():
                    remote = f"public/maps/{slug}/{filename}"
                    data = _fetch_raster(remote) if filename.endswith(".png") else fetch_github_file(SANDBOX_REPOSITORY, remote)
                    _atomic_write(path, data)
        return load_sandbox_terrain(directory, scene=scene)

    def get(self, scene: str, *, download: bool = False) -> TerrainModel:
        try:
            return self._sandbox_asset(scene, download=download)
        except (FileNotFoundError, KeyError):
            if download:
                raise
            try:
                return load_bax_terrain(MapLibrary(self.root.parent).get(scene))
            except (FileNotFoundError, KeyError) as fallback_error:
                raise FileNotFoundError(f"Terrain layers are not cached for {scene!r}") from fallback_error
