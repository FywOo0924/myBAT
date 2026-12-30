"""Local map asset cache with optional BAX/GitHub downloads."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
import urllib.request


BAX_REPOSITORY = "JohnJinHM/BAX"
BAX_MAP_ROOT = "public/replay-maps"


def normalize_scene(scene: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", scene.lower())


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def fetch_github_file(repo: str, path: str, *, timeout_s: float = 30.0, max_bytes: int = 32 * 1024 * 1024) -> bytes:
    """Fetch a repository file through the GitHub content API with a size limit."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid GitHub repository")
    if path.startswith("/") or ".." in Path(path).parts:
        raise ValueError("Invalid repository path")
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/contents/{path}",
        headers={"User-Agent": "ba-analyzer/0.1", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        payload = response.read(max_bytes * 2)
    document = json.loads(payload)
    if document.get("encoding") != "base64" or not isinstance(document.get("content"), str):
        raise ValueError(f"GitHub did not return a file for {repo}/{path}")
    data = base64.b64decode(document["content"])
    if len(data) > max_bytes:
        raise ValueError(f"Asset exceeds the {max_bytes}-byte limit: {repo}/{path}")
    return data


@dataclass(frozen=True)
class MapAsset:
    scene: str
    slug: str
    directory: Path
    info: dict[str, Any]

    @property
    def minimap_path(self) -> Path:
        return self.directory / "minimap.jpg"

    def public_info(self) -> dict[str, Any]:
        return {
            "scene": self.scene,
            "slug": self.slug,
            "size": self.info.get("size"),
            "bounds": self.info.get("bounds"),
            "objectives": self.info.get("objectives", []),
            "layouts": self.info.get("layouts", {}),
            "heights": self.info.get("heights"),
            "minimap_url": f"/api/maps/{self.slug}/minimap.jpg",
        }


class MapLibrary:
    def __init__(self, root: str | Path = "assets/maps"):
        self.root = Path(root).expanduser().resolve()

    @property
    def index_path(self) -> Path:
        return self.root / "bax-index.json"

    def _index(self, *, download: bool) -> list[dict[str, Any]]:
        if not self.index_path.is_file():
            if not download:
                raise FileNotFoundError(f"Map index is not cached: {self.index_path}")
            _atomic_write(self.index_path, fetch_github_file(BAX_REPOSITORY, f"{BAX_MAP_ROOT}/index.json"))
        value = json.loads(self.index_path.read_text(encoding="utf-8"))
        if not isinstance(value, list):
            raise ValueError("BAX map index must be a list")
        return value

    def find(self, scene: str, *, download: bool = False) -> dict[str, Any]:
        key = normalize_scene(scene)
        for entry in self._index(download=download):
            if normalize_scene(str(entry.get("scene", ""))) == key:
                return entry
        raise KeyError(f"No map asset found for scene {scene!r}")

    def get(self, scene: str, *, download: bool = False, include_heights: bool = False) -> MapAsset:
        entry = self.find(scene, download=download)
        slug = str(entry["slug"])
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise ValueError(f"Unsafe map slug: {slug!r}")
        directory = self.root / slug
        info_path = directory / "map.json"
        minimap_path = directory / "minimap.jpg"
        if download:
            if not info_path.is_file():
                _atomic_write(info_path, fetch_github_file(BAX_REPOSITORY, f"{BAX_MAP_ROOT}/{slug}/map.json"))
            if not minimap_path.is_file():
                _atomic_write(minimap_path, fetch_github_file(BAX_REPOSITORY, f"{BAX_MAP_ROOT}/{slug}/minimap.jpg"))
            if include_heights and not (directory / "terrain-heights.bin").is_file():
                _atomic_write(
                    directory / "terrain-heights.bin",
                    fetch_github_file(BAX_REPOSITORY, f"{BAX_MAP_ROOT}/{slug}/terrain-heights.bin"),
                )
        if not info_path.is_file() or not minimap_path.is_file():
            raise FileNotFoundError(f"Map assets are not cached for {scene}; run the assets command")
        info = json.loads(info_path.read_text(encoding="utf-8"))
        if normalize_scene(str(info.get("scene", ""))) != normalize_scene(scene):
            raise ValueError(f"Cached map scene mismatch: {info.get('scene')!r} != {scene!r}")
        return MapAsset(str(info["scene"]), slug, directory, info)
