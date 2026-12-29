"""Read-only FastAPI interface for imported replays and cached static assets."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.storage.repository import ReplayRepository
from ba_analyzer.terrain.maps import MapLibrary

STATIC_DIR = Path(__file__).with_name("static")


def create_app(
    database_path: str | Path = "data/ba_analyzer.db",
    *,
    assets_root: str | Path = "assets",
):
    try:
        from fastapi import FastAPI, HTTPException, Query
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles
    except ImportError as exc:  # pragma: no cover - exercised without web extras
        raise RuntimeError("Web dependencies are missing; install the 'web' extra") from exc

    database_path = Path(database_path).expanduser().resolve()
    assets_root = Path(assets_root).expanduser().resolve()
    maps = MapLibrary(assets_root / "maps")
    catalog = StaticCatalog(assets_root / "tables")
    try:
        catalog.load()
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        catalog = StaticCatalog(assets_root / "tables")  # numeric-ID fallback

    app = FastAPI(title="BA Analyzer", version="0.1.0a0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def repository() -> ReplayRepository:
        return ReplayRepository(database_path)

    def require_match(fight_id: int) -> dict[str, Any]:
        with repository() as repo:
            match = repo.get_match(fight_id)
        if match is None:
            raise HTTPException(status_code=404, detail=f"Fight {fight_id} is not imported")
        return match

    def player_view(player: dict[str, Any]) -> dict[str, Any]:
        result = dict(player)
        spec_ids = json.loads(result.pop("spec_ids_json", "[]"))
        result["spec_ids"] = spec_ids
        result["spec_names"] = [catalog.spec_name(int(spec)) for spec in spec_ids]
        return result

    def unit_view(unit: dict[str, Any]) -> dict[str, Any]:
        result = dict(unit)
        result["option_ids"] = json.loads(result.pop("option_ids_json", "[]"))
        result.update(catalog.unit_meta(int(result["unit_type_id"])))
        return result

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "database": str(database_path), "catalog_version": catalog.game_version}

    @app.get("/api/matches")
    def list_matches() -> list[dict[str, Any]]:
        with repository() as repo:
            return repo.list_matches()

    @app.get("/api/matches/{fight_id}")
    def match_detail(fight_id: int) -> dict[str, Any]:
        match = require_match(fight_id)
        with repository() as repo:
            players = [player_view(row) for row in repo.list_players(fight_id)]
            semantic = repo.semantic_counts(fight_id)
            analysis_run = repo.get_analysis_run(fight_id)
        map_info = None
        try:
            map_info = maps.get(str(match["map_scene"])).public_info()
        except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError):
            pass
        return {"match": match, "players": players, "semantic": semantic, "map": map_info, "analysis": analysis_run}

    @app.get("/api/matches/{fight_id}/units")
    def match_units(
        fight_id: int,
        player_id: int | None = None,
        zero_only: bool = False,
    ) -> list[dict[str, Any]]:
        require_match(fight_id)
        with repository() as repo:
            units = repo.list_units(fight_id, owner_player_id=player_id)
        if zero_only:
            units = [unit for unit in units if unit["is_zero_value_death"]]
        return [unit_view(unit) for unit in units]

    @app.get("/api/matches/{fight_id}/opening")
    def match_opening(fight_id: int, player_id: int | None = None) -> dict[str, Any]:
        require_match(fight_id)
        with repository() as repo:
            return repo.get_opening(fight_id, player_id)

    @app.get("/api/matches/{fight_id}/engagements")
    def match_engagements(fight_id: int) -> list[dict[str, Any]]:
        require_match(fight_id)
        with repository() as repo:
            return repo.list_engagement_results(fight_id)

    @app.get("/api/matches/{fight_id}/roi")
    def match_roi(fight_id: int, player_id: int | None = None) -> list[dict[str, Any]]:
        require_match(fight_id)
        with repository() as repo:
            rows = repo.list_roi_results(fight_id, player_id)
        for row in rows:
            row.update(catalog.unit_meta(int(row["unit_type_id"])))
        return rows

    @app.get("/api/matches/{fight_id}/timeline")
    def match_timeline(fight_id: int) -> dict[str, Any]:
        require_match(fight_id)
        with repository() as repo:
            players = {row["player_id"]: row for row in repo.list_players(fight_id)}
            deaths = repo.death_timeline(fight_id)
            objectives = repo.list_objective_events(fight_id)
        for death in deaths:
            death["victim_name"] = catalog.unit_name(int(death["victim_unit_type_id"])) if death["victim_unit_type_id"] is not None else "Unknown"
            death["killer_name"] = catalog.unit_name(int(death["killer_unit_type_id"])) if death["killer_unit_type_id"] is not None else "Unknown"
            victim = players.get(death["victim_player_id"])
            killer = players.get(death["killer_player_id"])
            death["victim_team"] = victim["team_id"] if victim else None
            death["killer_team"] = killer["team_id"] if killer else None
            death["map_x"] = death["x"]
            death["map_z"] = -death["z"] if death["z"] is not None else None
        return {"deaths": deaths, "objectives": objectives}

    @app.get("/api/matches/{fight_id}/positions")
    def match_positions(
        fight_id: int,
        t: float = Query(..., description="Battle time in seconds; deployment is negative"),
        player_id: int | None = None,
        entity_kind: str = Query("Unit", pattern="^(Unit|Supply|GhostRoot|Missile)$"),
    ) -> dict[str, Any]:
        require_match(fight_id)
        with repository() as repo:
            players = {row["player_id"]: row for row in repo.list_players(fight_id)}
            positions = repo.positions_at(fight_id, t, player_id=player_id, entity_kind=entity_kind)
        for position in positions:
            position["name"] = catalog.unit_name(int(position["unit_type_id"])) if position["unit_type_id"] is not None else position["entity_kind"]
            player = players.get(position["owner_player_id"])
            position["team_id"] = player["team_id"] if player else None
            position["map_x"] = position["x"]
            position["map_z"] = -position["z"] if position["z"] is not None else None
        return {"t": t, "positions": positions}

    @app.get("/api/maps/{slug}/minimap.jpg")
    def minimap(slug: str):
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise HTTPException(status_code=400, detail="Invalid map slug")
        path = maps.root / slug / "minimap.jpg"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Map minimap is not cached")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html")

    return app
