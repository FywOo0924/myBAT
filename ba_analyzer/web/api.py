"""Local replay import and report API."""

import asyncio
from functools import lru_cache
import hashlib
import json
import math
import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path
import re
from typing import Any

from ba_analyzer import __version__
from ba_analyzer.analytics.force_density import (
    ADVANTAGE_RATIO, DEFAULT_RADIUS_M, FORCE_DENSITY_ASSUMPTIONS, MIN_DECLINE_FRACTION,
    MIN_HOLD_S, MIN_LOSS_FRACTION, objective_sectors, sector_density, summarize_force_density,
)
from ba_analyzer.analytics.hotspots import supply_hotspots
from ba_analyzer.analytics.logistics import supply_audit, supply_outcome
from ba_analyzer.analytics.unit_sites import unit_hotspots
from ba_analyzer.analytics.sightlines import reverse_sightlines
from ba_analyzer.terrain.loader import TerrainLibrary
from ba_analyzer.analytics.review import select_moments
from ba_analyzer.parser.downloader import DEFAULT_MAX_REPLAY_BYTES
from ba_analyzer.pipeline import import_replay
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.archive import load_replay
from ba_analyzer.storage.repository import ReplayRepository
from ba_analyzer.terrain.maps import MapLibrary

STATIC_DIR = Path(__file__).with_name("static")
ENGAGEMENT_LEAD_S = 15.0


def _engagement_force_density(
    repo: ReplayRepository, fight_id: int, engagement: dict[str, Any],
    units: list[dict[str, Any]], catalog: StaticCatalog, map_info: dict | None = None,
) -> dict[str, Any]:
    match = repo.get_match(fight_id)
    center_x = engagement.get("center_x")
    center_z = engagement.get("center_z")
    if (match is None or match["battle_start_stream_ms"] is None
            or not all(isinstance(value, (int, float)) and math.isfinite(value)
                       for value in (center_x, center_z))):
        return {"status": "unavailable", "snapshots": []}
    players = repo.list_players(fight_id)
    start = engagement["start_s"]
    end = engagement["end_s"]
    earliest = -match["battle_start_stream_ms"] / 1000
    times = (
        ("before", max(earliest, start - ENGAGEMENT_LEAD_S)),
        ("during", (start + end) / 2),
        ("end", end),
    )
    snapshots = []
    samples = []
    found_positions = False
    for phase, battle_s in times:
        positions = repo.positions_at(fight_id, battle_s)
        found_positions |= bool(positions)
        samples.append((phase, battle_s, positions))
        snapshot = summarize_force_density(
            positions, units, players, catalog, center_x=center_x, center_z=center_z,
            radius_m=DEFAULT_RADIUS_M, battle_s=battle_s,
        )
        snapshots.append({"phase": phase, "has_world_positions": bool(positions), **snapshot})
    return {
        "status": "estimated" if found_positions else "unavailable",
        "radius_m": DEFAULT_RADIUS_M,
        "area_km2": math.pi * (DEFAULT_RADIUS_M / 1000) ** 2,
        "assumptions": FORCE_DENSITY_ASSUMPTIONS,
        "snapshots": snapshots if found_positions else [],
        "sectors": sector_density(map_info, samples, units, players, catalog, engagement,
                                  repo.list_objective_events(fight_id)) if found_positions and map_info else [],
        "rules": {"advantage": ADVANTAGE_RATIO, "hold_s": MIN_HOLD_S,
                  "decline": MIN_DECLINE_FRACTION, "loss": MIN_LOSS_FRACTION},
    }


def create_app(
    database_path: str | Path = "data/ba_analyzer.db",
    *,
    assets_root: str | Path = "assets",
):
    try:
        from fastapi import Depends, FastAPI, HTTPException, Query, Request
        from starlette.concurrency import run_in_threadpool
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

    app = FastAPI(title="BA Analyzer", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    import_lock = asyncio.Lock()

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
        result["is_short_zero_damage"] = bool(result["is_zero_value_death"])
        return result

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "database": str(database_path), "catalog_version": catalog.game_version}

    @app.get("/api/matches")
    def list_matches() -> list[dict[str, Any]]:
        with repository() as repo:
            return repo.list_matches()

    @app.post("/api/import", status_code=201)
    async def upload_replay(request: Request) -> dict[str, Any]:
        if request.headers.get("content-type", "").split(";", 1)[0] not in {
            "application/zip", "application/x-zip-compressed", "application/octet-stream",
        }:
            raise HTTPException(415, "Upload a .replay.zip file")
        # A custom header prevents cross-origin browser forms from triggering local imports.
        if "x-replay-filename" not in request.headers:
            raise HTTPException(400, "Missing X-Replay-Filename header")
        imports = database_path.parent / "replays"
        imports.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        with tempfile.NamedTemporaryFile(dir=imports, suffix=".part", delete=False) as handle:
            temporary = Path(handle.name)
            try:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > DEFAULT_MAX_REPLAY_BYTES:
                        raise HTTPException(413, "Replay archive exceeds the upload limit")
                    handle.write(chunk)
                    digest.update(chunk)
            except BaseException:
                handle.close()
                temporary.unlink(missing_ok=True)
                raise
        replay = imports / f"{digest.hexdigest()}.replay.zip"
        try:
            with zipfile.ZipFile(temporary) as archive:
                if sum(item.file_size for item in archive.infolist()) > DEFAULT_MAX_REPLAY_BYTES * 2:
                    raise HTTPException(413, "Replay contents exceed the uncompressed size limit")
            load_replay(temporary)
            async with import_lock:
                created = not replay.exists()
                if created:
                    os.replace(temporary, replay)
                try:
                    result = await run_in_threadpool(
                        import_replay, replay, database_path, include_tactics=True, assets_root=assets_root,
                    )
                except (ValueError, KeyError, zipfile.BadZipFile, sqlite3.DatabaseError):
                    if created:
                        replay.unlink(missing_ok=True)
                    raise
        except (ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            temporary.unlink(missing_ok=True)
        return {"fight_id": result.match.fight_id}

    @app.get("/api/matches/{fight_id}")
    def match_detail(fight_id: int) -> dict[str, Any]:
        match = require_match(fight_id)
        with repository() as repo:
            players = [player_view(row) for row in repo.list_players(fight_id)]
            semantic = repo.semantic_counts(fight_id)
            analysis_run = repo.get_analysis_run(fight_id)
            if analysis_run is not None:
                for key in ("mobility", "coverage"):
                    analysis_run["diagnostics"].pop(key, None)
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

    def sector_map(scene):
        try:
            return maps.get(scene).info
        except (OSError, KeyError, ValueError):
            return None

    @app.get("/api/matches/{fight_id}/sector-signals")
    def match_sector_signals(fight_id: int) -> dict[str, Any]:
        match = require_match(fight_id)
        info = sector_map(match["map_scene"])
        if match["battle_start_stream_ms"] is None or not objective_sectors(info):
            return {"status": "unavailable", "signals": []}
        signals = []
        with repository() as repo:
            repo.connection.execute("BEGIN")
            units = repo.list_units(fight_id)
            summaries = repo.list_engagement_results(fight_id)
            for item in summaries:
                counts = item["event_counts"]
                if not counts.get("death") and (not counts.get("damage") or item["duration_s"] < MIN_HOLD_S):
                    continue
                detail = repo.get_engagement_result(fight_id, item["engagement_id"])
                result = _engagement_force_density(repo, fight_id, detail, units, catalog, info)
                for sector in result.get("sectors", []):
                    assessment = sector["assessment"]
                    if assessment["status"] in ("holding", "collapse"):
                        signals.append({"engagement_id": item["engagement_id"], "start_s": item["start_s"],
                                        "uid": sector["uid"], "name": sector["name"], **assessment})
        signals.sort(key=lambda row: (row["status"] != "collapse", row["start_s"], row["uid"]))
        return {"status": "ready", "engagement_count": len(summaries), "signals": signals}

    @app.get("/api/matches/{fight_id}/engagements/{engagement_id}")
    def engagement_detail(fight_id: int, engagement_id: str) -> dict[str, Any]:
        with repository() as repo:
            repo.connection.execute("BEGIN")
            result = repo.get_engagement_result(fight_id, engagement_id)
            if result is None:
                raise HTTPException(404, "Engagement is not available")
            units = repo.list_units(fight_id)
            map_info = sector_map(repo.get_match(fight_id)["map_scene"])
            result["force_density"] = _engagement_force_density(repo, fight_id, result, units, catalog, map_info)
            names = {item["net_id"]: catalog.unit_name(item["unit_type_id"]) for item in units}
        for event in result["events"]:
            event["unit_name"] = names.get(event["unit_net_id"])
            event["target_name"] = names.get(event["target_net_id"])
        return result

    @app.get("/api/matches/{fight_id}/review")
    def personal_review(fight_id: int, player_id: int | None = None) -> dict[str, Any]:
        match = require_match(fight_id)
        with repository() as repo:
            players = repo.list_players(fight_id)
            players_by_id = {player["player_id"]: player for player in players}
            if player_id is None:
                player_id = next(iter(players_by_id), None)
            elif player_id not in players_by_id:
                raise HTTPException(404, "Player is not in this match")
            player = players_by_id.get(player_id)
            analysis = repo.get_analysis_run(fight_id) or {}
            details = analysis.get("diagnostics", {})
            units = [unit_view(unit) for unit in repo.list_units(fight_id, owner_player_id=player_id)] if player else []
            deaths = repo.death_timeline(fight_id)
            engagements = repo.list_engagement_results(fight_id)
            captures = repo.list_objective_events(fight_id)
        coverage = details.get("coverage", {"status": "unavailable", "alerts": []})
        alerts = [
            alert for alert in coverage.get("alerts", [])
            if alert["player_id"] == player_id or player_id in alert.get("detail", {}).get("player_ids", [])
        ]
        mobility = details.get("mobility", {})
        objectives = mobility.get("objectives", [])
        entries = [entry for objective in objectives for entry in objective["first_entries"]
                   if entry["player_id"] == player_id]
        named_zones = {objective["zone_uid"]: objective["zone_name"] for objective in objectives}
        highlights = [
            {"battle_s": event["battle_s"], "zone_id": event["zone_id"], "title": f"参与占领 {named_zones.get(event['zone_id'], event['zone_id'])} 点",
             "summary": f"回放占点事件 #{event['event_idx']}"}
            for event in captures
            if player is not None and event["player_id"] == player_id and event["taken"]
        ][:3]
        return {
            "player_id": player_id, "highlights": highlights,
            "statistics": {
                "destruction_score": player["destruction_score"] if player else None,
                "losses_score": player["losses_score"] if player else None,
            },
            "moments": select_moments(deaths, engagements, units, alerts, entries) if player else [],
            "provenance": {
                **details.get("provenance", {}), "analysis_version": analysis.get("analysis_version"),
                "created_at": analysis.get("created_at"), "replay_sha256": match["replay_sha256"],
                "roi": details.get("roi", {}), "opening": details.get("opening", {}),
            },
            "coverage": {**coverage, "alerts": alerts},
            "mobility": {
                "status": mobility.get("navigation_status", "unavailable"),
                "entries": entries, "objectives": [
                    {key: value for key, value in objective.items() if key != "first_entries"}
                    for objective in objectives
                ],
                "warnings": mobility.get("warnings", []),
            },
        }

    def site_filters(
        phase: int | None = Query(None, ge=0, le=3),
        control: str | None = Query(None, pattern="^(leading|even|trailing|unknown)$"),
        elo_min: float | None = None, elo_max: float | None = None, elo_unknown: bool = False,
    ) -> dict[str, Any]:
        if any(v is not None and (not math.isfinite(v) or v < 0) for v in (elo_min, elo_max)):
            raise HTTPException(422, "ELO bounds must be finite and non-negative")
        if elo_min is not None and elo_max is not None and elo_min >= elo_max:
            raise HTTPException(422, "ELO upper bound must exceed lower bound")
        if elo_unknown and (elo_min is not None or elo_max is not None):
            raise HTTPException(422, "Unknown ELO cannot be combined with ELO bounds")
        return dict(phase=phase, control=control, elo_min=elo_min, elo_max=elo_max, elo_unknown=elo_unknown)

    @app.get("/api/matches/{fight_id}/hotspots")
    def match_hotspots(
        fight_id: int, kind: str = Query(..., pattern="^(atgm|recon|sam|artillery|supply)$"),
        team: int | None = Query(None, ge=0, le=1),
        filters: dict = Depends(site_filters),
    ) -> dict[str, Any]:
        require_match(fight_id)
        with repository() as repo:
            reports, missing = repo.unit_site_reports(fight_id, supply=kind == "supply")
        return {**unit_hotspots(reports, kind, team, **filters), "missing_matches": missing}

    @lru_cache(maxsize=1)
    def sight_terrain(scene: str):
        return TerrainLibrary(assets_root / "maps" / "terrain").get(scene)

    @app.get("/api/matches/{fight_id}/sightlines")
    def match_sightlines(
        fight_id: int, x: float, z: float, team: int = Query(..., ge=0, le=1),
        filters: dict = Depends(site_filters),
    ) -> dict[str, Any]:
        match = require_match(fight_id)
        scene = str(match["map_scene"])
        if not all(math.isfinite(v) for v in (x, z)):
            raise HTTPException(422, "Map coordinates must be finite")
        try:
            bounds = maps.get(scene).info.get("bounds")
        except (OSError, ValueError, KeyError):
            bounds = None
        if bounds and not (bounds["xmin"] <= x <= bounds["xmax"] and bounds["zmin"] <= z <= bounds["zmax"]):
            raise HTTPException(422, "Point outside replay map")
        try:
            terrain = sight_terrain(scene)
        except (ImportError, OSError, KeyError, ValueError):
            terrain = None
        with repository() as repo:
            reports, missing = repo.unit_site_reports(fight_id, loadouts=True)
        result = reverse_sightlines(reports, catalog, terrain, (x, z), team, **filters)
        return {**result, "missing_matches": missing}

    @app.get("/api/matches/{fight_id}/supplies")
    def match_supplies(fight_id: int) -> dict[str, Any]:
        require_match(fight_id)
        with repository() as repo:
            sites = repo.supply_sites(fight_id)
            current = [site for site in sites if site["fight_id"] == fight_id]
            audit = supply_audit(current, repo.death_timeline(fight_id), repo.list_players(fight_id))
            for event in audit["events"]:
                for death in event["nearby_deaths"]:
                    death["hp_drops"] = repo.damage_in_window(
                        fight_id, death["victim_net_id"], event["end_stream_ms"], round(audit["window_s"] * 1000),
                    )
        hotspots = supply_hotspots(
            {**site, "exploded": supply_outcome(site) == "exploded"} for site in sites
        )
        return {"audit": audit, "hotspots": hotspots}

    @app.get("/api/matches/{fight_id}/roi")
    def match_roi(fight_id: int, player_id: int | None = None) -> list[dict[str, Any]]:
        require_match(fight_id)
        with repository() as repo:
            rows = repo.list_roi_results(fight_id, player_id)
        for row in rows:
            row.update(catalog.unit_meta(int(row["unit_type_id"])))
        return rows

    @app.get("/api/matches/{fight_id}/roi/{net_id}/evidence")
    def roi_evidence(fight_id: int, net_id: int) -> list[dict[str, Any]]:
        require_match(fight_id)
        with repository() as repo:
            return repo.list_roi_evidence(fight_id, net_id)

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
        t: float = Query(..., gt=-1e9, lt=1e9, description="Battle time in seconds; deployment is negative"),
        player_id: int | None = None,
        entity_kind: str = Query("Unit", pattern="^(Unit|Supply|GhostRoot|Missile)$"),
    ) -> dict[str, Any]:
        require_match(fight_id)
        with repository() as repo:
            players = {row["player_id"]: row for row in repo.list_players(fight_id)}
            positions = repo.positions_at(fight_id, t, player_id=player_id, entity_kind=entity_kind)
        for position in positions:
            if position["unit_type_id"] is not None:
                position.update(catalog.unit_meta(int(position["unit_type_id"])))
            else:
                position.update({
                    "name": position["entity_kind"], "category": position["entity_kind"],
                    "role": position["entity_kind"], "type": position["entity_kind"],
                })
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
