"""Prepare one or more replay files for the local report."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
import sys
from threading import Event

from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.downloader import download_public_replay
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.pipeline import import_replay
from ba_analyzer.storage.repository import ANALYSIS_VERSION, ReplayRepository
from ba_analyzer.terrain.maps import MapLibrary
from ba_analyzer.terrain.navigation_assets import NavigationLibrary


SAMPLE = Path("samples/fight_10348003.replay.zip")


def cache_scene(scene: str, assets_root: Path) -> list[str]:
    from ba_analyzer.terrain.loader import TerrainLibrary

    root = assets_root / "maps"
    warnings = []
    for label, fetch in (
        ("map", lambda: MapLibrary(root).get(scene, download=True, include_heights=True)),
        ("navigation", lambda: NavigationLibrary(root / "navigation").get(scene, download=True)),
        ("terrain", lambda: TerrainLibrary(root / "terrain").get(scene, download=True)),
    ):
        try:
            fetch()
        except (ImportError, OSError, KeyError, ValueError) as exc:
            warnings.append(f"{scene} {label}: {exc}")
    return warnings


def replay_directories() -> list[Path]:
    user_profile = os.environ.get("USERPROFILE")
    if not user_profile:
        return []
    low = Path(user_profile) / "AppData" / "LocalLow"
    return [path for path in low.glob("*/*/Downloads/Replays")
            if "brokenarrow" in path.parent.parent.name.lower().replace(" ", "")]


def prepare_local(database: Path, assets_root: Path, replays: list[Path], *, scan: bool = False) -> int:
    explicit_paths = {path.expanduser().resolve() for path in replays}
    pending = set(explicit_paths)
    if scan:
        for folder in replay_directories():
            pending.update(path.resolve() for path in folder.glob("*.replay.zip"))
    with ReplayRepository(database) as repo:
        matches = repo.list_matches()
        for match in matches:
            fight_id = match["fight_id"]
            analysis = repo.get_analysis_run(fight_id)
            path = Path(match["replay_path"]).expanduser().resolve()
            if analysis and analysis["analysis_version"] == ANALYSIS_VERSION and path in pending:
                try:
                    if load_replay(path).sha256() == match["replay_sha256"]:
                        pending.discard(path)
                except (OSError, ValueError):
                    pass
            if not analysis or analysis["analysis_version"] != ANALYSIS_VERSION:
                if path.is_file():
                    pending.add(path)
                else:
                    print(f"Find the original replay to update fight {fight_id}: {path}", file=sys.stderr)

    if not matches and not pending:
        pending.add(SAMPLE.resolve() if SAMPLE.is_file() else download_public_replay(10348003, SAMPLE.parent))

    if not pending:
        return 0
    try:
        StaticCatalog(assets_root / "tables").load(download=True)
    except (OSError, KeyError, ValueError) as exc:
        print(f"Static catalog unavailable: {exc}", file=sys.stderr)
    failed = False
    prepared_scenes: set[str] = set()
    for path in sorted(pending):
        try:
            scene = parse_match(load_replay(path)).map_scene
            if scene not in prepared_scenes:
                for warning in cache_scene(scene, assets_root):
                    print(warning, file=sys.stderr)
                prepared_scenes.add(scene)
            print(f"Analyzing {path.name}", flush=True)
            result = import_replay(path, database, include_tactics=True, assets_root=assets_root)
            print(f"Imported fight {result.match.fight_id}", flush=True)
        except (OSError, ValueError, KeyError) as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            failed |= not scan or path in explicit_paths
    return int(failed)


def watch_replays(stop: Event, database: Path, assets_root: Path, *, interval_s: float = 5.0) -> None:
    """Discover new Windows replays after their size and timestamp stabilize."""
    previous: dict[Path, tuple[int, int]] = {}
    attempted: dict[Path, tuple[int, int]] = {}
    while not stop.is_set():
        current: dict[Path, tuple[int, int]] = {}
        for folder in replay_directories():
            for path in folder.glob("*.replay.zip"):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                current[path] = (stat.st_size, stat.st_mtime_ns)
        pending = []
        for path, fingerprint in current.items():
            if fingerprint == previous.get(path) and fingerprint != attempted.get(path):
                attempted[path] = fingerprint
                pending.append(path)
        attempted = {path: fingerprint for path, fingerprint in attempted.items() if path in current}
        previous = current
        if pending:
            try:
                prepare_local(database, assets_root, pending)
            except (OSError, ValueError, sqlite3.Error) as exc:
                print(f"Replay scan: {exc}", file=sys.stderr)
        stop.wait(interval_s)
