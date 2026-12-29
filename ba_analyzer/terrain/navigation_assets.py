"""Cache ba-sandbox native navigation graphs separately from BAX map art."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

from .maps import _atomic_write, fetch_github_file, normalize_scene


SANDBOX_REPOSITORY = "exusiaiwei/ba-sandbox"


@dataclass(frozen=True)
class NavigationAsset:
    scene: str
    slug: str
    directory: Path
    info: dict[str, Any]

    @property
    def graph_path(self) -> Path:
        return self.directory / "navigation.bin"


class NavigationLibrary:
    def __init__(self, root: str | Path = "assets/maps/navigation"):
        self.root = Path(root).expanduser().resolve()

    @property
    def index_path(self) -> Path:
        return self.root / "sandbox-index.json"

    def _index(self, download: bool) -> list[dict[str, Any]]:
        if not self.index_path.is_file():
            if not download:
                raise FileNotFoundError(self.index_path)
            _atomic_write(self.index_path, fetch_github_file(SANDBOX_REPOSITORY, "public/maps/index.json"))
        value = json.loads(self.index_path.read_text(encoding="utf-8"))
        if not isinstance(value, list):
            raise ValueError("Sandbox map index must be a list")
        return value

    def get(self, scene: str, *, download: bool = False) -> NavigationAsset:
        key = normalize_scene(scene)
        entry = next((item for item in self._index(download) if normalize_scene(str(item.get("scene", ""))) == key), None)
        if entry is None:
            raise KeyError(f"No sandbox navigation data for {scene!r}")
        slug = str(entry["slug"])
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise ValueError(f"Unsafe sandbox map slug: {slug}")
        directory = self.root / slug
        info_path = directory / "map.json"
        graph_path = directory / "navigation.bin"
        if download:
            if not info_path.is_file():
                _atomic_write(info_path, fetch_github_file(SANDBOX_REPOSITORY, f"public/maps/{slug}/map.json"))
            if not graph_path.is_file():
                _atomic_write(
                    graph_path,
                    fetch_github_file(SANDBOX_REPOSITORY, f"public/maps/{slug}/navigation.bin", max_bytes=64 * 1024 * 1024),
                )
        if not info_path.is_file() or not graph_path.is_file():
            raise FileNotFoundError(f"Native navigation graph is not cached for {scene}")
        info = json.loads(info_path.read_text(encoding="utf-8"))
        if normalize_scene(str(info.get("scene", entry.get("scene", "")))) != key:
            # sandbox map.json currently relies on the index scene field; accept an omitted field.
            if "scene" in info:
                raise ValueError(f"Navigation scene mismatch: {info['scene']!r} != {scene!r}")
        return NavigationAsset(str(entry["scene"]), slug, directory, info)
