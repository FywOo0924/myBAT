"""Command-line entry point for local replay analysis."""

from __future__ import annotations

import argparse
from dataclasses import asdict, is_dataclass
import json
from pathlib import Path
import sys
from typing import Any

from ba_analyzer.pipeline import ImportResult, import_replay, inspect_replay


def _json_default(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, tuple):
        return list(value)
    raise TypeError(type(value).__name__)


def _summary(result: ImportResult) -> dict[str, Any]:
    match = result.match
    return {
        "fight_id": match.fight_id,
        "client_version": match.client_version,
        "map": match.map_name or match.map_scene,
        "duration_s": match.duration_s,
        "players": len(match.players),
        "units": len(match.units),
        "unit_deaths": len(match.unit_deaths),
        "winner_team": match.winner_team,
        "zero_value_deaths": len(result.zero_value_deaths),
        "stream": result.stream_summary,
    }


def _print_human(result: ImportResult, *, imported_to: Path | None = None) -> None:
    match = result.match
    print(f"Fight {match.fight_id} | {match.client_version} | {match.map_name or match.map_scene}")
    print(f"Duration: {match.duration_s:.1f}s | Winner team: {match.winner_team}")
    print(f"Players: {len(match.players)} | Units: {len(match.units)} | Kill relations: {len(match.unit_deaths)}")
    print(f"Zero-value deaths (default heuristic): {len(result.zero_value_deaths)}")
    if imported_to is not None:
        print(f"SQLite: {imported_to}")
    if result.stream_summary is not None:
        print("Stream:", json.dumps(result.stream_summary, ensure_ascii=False, default=_json_default))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ba-analyzer")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("inspect", "Parse a replay without writing the database"),
        ("import", "Normalize and import a replay into SQLite"),
    ):
        command = subparsers.add_parser(name, help=help_text)
        command.add_argument("replay", type=Path)
        command.add_argument("--stream", action="store_true", help="Also decode and summarize session.bin")
        command.add_argument("--semantic", action="store_true", help="Decode/store spawns, positions, removals and objectives")
        command.add_argument("--tactics", action="store_true", help="Run opening, mobility, engagement, ROI and coverage analysis")
        command.add_argument("--json", action="store_true", help="Print a machine-readable summary")
        command.add_argument("--assets", type=Path, default=Path("assets"))
        if name == "import":
            command.add_argument("--db", type=Path, default=Path("data/ba_analyzer.db"))
    download = subparsers.add_parser("download", help="Download and validate a public replay by fight ID")
    download.add_argument("fight_id", type=int)
    download.add_argument("--output-dir", type=Path, default=Path("samples"))
    download.add_argument("--overwrite", action="store_true")
    assets = subparsers.add_parser("assets", help="Cache static unit tables and optionally one scene's map")
    assets.add_argument("scene", nargs="?", help="Scene name, for example NuclearLenin")
    assets.add_argument("--maps-root", type=Path, default=Path("assets/maps"))
    assets.add_argument("--tables-root", type=Path, default=Path("assets/tables"))
    assets.add_argument("--heights", action="store_true", help="Also cache the terrain height grid")
    prepare = subparsers.add_parser("prepare", help="Import replays and refresh outdated analyses")
    prepare.add_argument("--db", type=Path, default=Path("data/ba_analyzer.db"))
    prepare.add_argument("--assets", type=Path, default=Path("assets"))
    prepare.add_argument("--replay", type=Path, action="append", default=[])
    prepare.add_argument("--scan", action="store_true", help="Find local Windows replays")
    serve = subparsers.add_parser("serve", help="Start the local replay dashboard")
    serve.add_argument("--db", type=Path, default=Path("data/ba_analyzer.db"))
    serve.add_argument("--assets", type=Path, default=Path("assets"))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--open-browser", action="store_true")
    serve.add_argument("--watch-replays", action="store_true", help="Automatically import new local Windows replays")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "download":
        from ba_analyzer.parser.downloader import download_public_replay

        path = download_public_replay(args.fight_id, args.output_dir, overwrite=args.overwrite)
        print(path)
        return 0
    if args.command == "prepare":
        from ba_analyzer.setup_local import prepare_local

        return prepare_local(args.db, args.assets, args.replay, scan=args.scan)
    if args.command == "serve":
        import threading
        import uvicorn
        from ba_analyzer.web.api import create_app

        if args.open_browser:
            import time
            import urllib.request
            import webbrowser

            def open_when_ready() -> None:
                url = f"http://127.0.0.1:{args.port}"
                for _ in range(60):
                    try:
                        with urllib.request.urlopen(f"{url}/api/health", timeout=1):
                            webbrowser.open(url)
                            return
                    except OSError:
                        time.sleep(0.5)

            threading.Thread(target=open_when_ready, daemon=True).start()
        stop = threading.Event()
        if args.watch_replays:
            from ba_analyzer.setup_local import watch_replays

            threading.Thread(target=watch_replays, args=(stop, args.db, args.assets), daemon=True).start()
        try:
            uvicorn.run(create_app(args.db, assets_root=args.assets), host=args.host, port=args.port)
        finally:
            stop.set()
        return 0
    if args.command == "assets":
        from ba_analyzer.parser.catalog import StaticCatalog
        from ba_analyzer.terrain.maps import MapLibrary
        from ba_analyzer.terrain.navigation_assets import NavigationLibrary

        catalog = StaticCatalog(args.tables_root).load(download=True)
        result: dict[str, Any] = {"catalog_version": catalog.game_version, "units": len(catalog.units)}
        if args.scene:
            asset = MapLibrary(args.maps_root).get(args.scene, download=True, include_heights=args.heights)
            result["map"] = asset.public_info()
            navigation = NavigationLibrary(args.maps_root / "navigation").get(args.scene, download=True)
            result["navigation"] = {"slug": navigation.slug, "path": str(navigation.graph_path)}
            if args.heights:
                from ba_analyzer.terrain.loader import TerrainLibrary

                try:
                    terrain = TerrainLibrary(args.maps_root / "terrain").get(args.scene, download=True)
                    result["terrain"] = terrain.diagnostics()
                except (ImportError, OSError, KeyError, ValueError) as exc:
                    result["terrain"] = {"status": "unavailable", "reason": str(exc)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "inspect":
        result = inspect_replay(
            args.replay, include_stream=args.stream, include_semantic=args.semantic,
            include_tactics=args.tactics, assets_root=args.assets,
        )
        imported_to = None
    else:
        result = import_replay(
            args.replay, args.db, include_stream=args.stream, include_semantic=args.semantic,
            include_tactics=args.tactics, assets_root=args.assets,
        )
        imported_to = args.db
    if args.json:
        print(json.dumps(_summary(result), ensure_ascii=False, indent=2, default=_json_default))
    else:
        _print_human(result, imported_to=imported_to)
    return 0


if __name__ == "__main__":
    sys.exit(main())
