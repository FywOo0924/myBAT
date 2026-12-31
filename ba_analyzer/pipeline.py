"""Application-level replay import pipeline shared by CLI and future web API."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any

from ba_analyzer.analytics.combat import CombatAnalysis, analyze_combat
from ba_analyzer.analytics.economy import analyze_economy
from ba_analyzer.analytics.mobility import MobilityAnalysis, analyze_mobility
from ba_analyzer.terrain.navigation_assets import NavigationLibrary
from ba_analyzer.terrain.routing import Router, load_navigation
from ba_analyzer import __version__
from ba_analyzer.analytics.opening import OpeningAnalysis, OpeningConfig, analyze_opening
from ba_analyzer.analytics.roi import ROIAnalysis, analyze_roi
from ba_analyzer.analytics.unit_sites import analyze_sites
from ba_analyzer.analytics.shoot_scoot import analyze_scoot
from ba_analyzer.analytics.survival import find_zero_value_deaths
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.terrain.maps import MapLibrary
from ba_analyzer.parser.archive import ReplayBundle, load_replay
from ba_analyzer.parser.clock import ClockCalibration, ClockCalibrationError, calibrate_clock
from ba_analyzer.parser.model_parser import MatchRecord, UnitRecord, parse_match
from ba_analyzer.parser.semantic import SemanticParseResult, parse_semantic_stream
from ba_analyzer.parser.stream_parser import iter_session_records, summarize_session
from ba_analyzer.storage.repository import ReplayRepository


@dataclass(frozen=True)
class TacticsResult:
    opening: OpeningAnalysis
    combat: CombatAnalysis
    roi: ROIAnalysis
    mobility: MobilityAnalysis
    coverage: dict[str, Any]
    economy: dict[str, Any]
    unit_sites: dict[str, Any]
    scoot: dict[str, Any]
    provenance: dict[str, Any]

    def summary(self) -> dict[str, int]:
        return {
            "opening_purchases": sum(len(item.purchases) for item in self.opening.players.values()),
            "engagements": len(self.combat.engagements),
            "roi_units": len(self.roi.units),
            "roi_attributions": len(self.roi.attributions),
            "mobility_entries": self.mobility.entry_count,
            "coverage_alerts": len(self.coverage.get("alerts", [])),
        }


@dataclass(frozen=True)
class ImportResult:
    match: MatchRecord
    zero_value_deaths: tuple[UnitRecord, ...]
    stream_summary: Any | None = None
    tactics: TacticsResult | None = None


@dataclass(frozen=True)
class _StreamDiagnostics:
    summary: dict[str, Any]
    semantic: SemanticParseResult | None
    calibration: ClockCalibration | None


def _stream_diagnostics(bundle: ReplayBundle, match: MatchRecord, *, semantic: bool) -> _StreamDiagnostics:
    data = bundle.read_stream()
    semantic_result = parse_semantic_stream(data, match=match) if semantic else None
    summary = semantic_result.stream_summary() if semantic_result is not None else summarize_session(data)
    calibration: ClockCalibration | None = None
    try:
        calibration = calibrate_clock(
            iter_session_records(data),
            fight_start_unix=match.start_time_unix,
            declared_duration_s=match.duration_s,
        )
    except ClockCalibrationError as exc:
        summary["clock"] = {"status": "uncalibrated", "reason": str(exc)}
    else:
        summary["clock"] = calibration.as_dict()
    if semantic_result is not None:
        summary["semantic"] = semantic_result.summary()
    return _StreamDiagnostics(summary, semantic_result, calibration)


def _fingerprints(paths: dict[str, Path]) -> dict[str, str]:
    result = {}
    for name, path in paths.items():
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
            result[name] = digest.hexdigest()
    return result


def _analyze_tactics(
    match: MatchRecord,
    diagnostics: _StreamDiagnostics | None,
    assets_root: Path,
) -> TacticsResult:
    from ba_analyzer.analytics.frontline import analyze_frontline

    if diagnostics is None or diagnostics.semantic is None or diagnostics.calibration is None:
        raise ValueError("Tactical analysis requires semantic events and a calibrated battle clock")
    semantic = diagnostics.semantic
    clock = diagnostics.calibration
    maps_root = assets_root / "maps"
    map_info = None
    file_paths: dict[str, Path] = {}
    try:
        map_asset = MapLibrary(maps_root).get(match.map_scene)
        map_info = map_asset.info
        file_paths["map"] = map_asset.directory / "map.json"
    except (OSError, KeyError, ValueError):
        pass
    catalog = StaticCatalog(assets_root / "tables")
    try:
        catalog.load()
        file_paths.update(units=catalog.units_path, replay_tables=catalog.replay_tables_path,
                          status_limits=catalog.status_limits_path)
    except (OSError, KeyError, ValueError):
        catalog = StaticCatalog(catalog.root)
    router = None
    try:
        navigation = NavigationLibrary(maps_root / "navigation").get(match.map_scene)
        nav = load_navigation(navigation.graph_path)
        if map_info and list(map_info.get("size", [])) == [nav.map_width, nav.map_height]:
            router = Router(nav)
            file_paths["navigation"] = navigation.graph_path
    except (OSError, KeyError, ValueError):
        pass
    terrain = None
    try:
        from ba_analyzer.terrain.loader import TerrainLibrary

        terrain = TerrainLibrary(maps_root / "terrain").get(match.map_scene)
    except (ImportError, OSError, KeyError, ValueError):
        pass
    coverage = analyze_frontline(match, semantic, catalog, clock, map_info=map_info, terrain=terrain).as_dict()
    coverage["status"] = "terrain_estimate" if terrain else "proximity_only"
    roi = analyze_roi(match, semantic, catalog)
    return TacticsResult(
        opening=analyze_opening(match, semantic, catalog, clock),
        combat=analyze_combat(match, semantic, clock, map_info=map_info),
        roi=roi,
        scoot=analyze_scoot(match, semantic, clock, catalog),
        unit_sites=analyze_sites(match, semantic, clock, catalog, roi),
        mobility=analyze_mobility(match, semantic, catalog, clock, map_info or {}, router=router),
        coverage=coverage,
        economy=analyze_economy(match, semantic, clock, catalog),
        provenance={
            "parser_version": __version__, "catalog_version": catalog.game_version or None,
            "client_version": match.client_version, "assets_sha256": _fingerprints(file_paths),
            "clock": clock.as_dict(), "semantic": semantic.summary(),
            "opening_config": OpeningConfig().__dict__,
        },
    )


def inspect_replay(
    path: str | Path,
    *,
    include_stream: bool = False,
    include_semantic: bool = False,
    include_tactics: bool = False,
    assets_root: str | Path = "assets",
) -> ImportResult:
    bundle = load_replay(path)
    match = parse_match(bundle)
    diagnostics = (
        _stream_diagnostics(bundle, match, semantic=include_semantic or include_tactics)
        if include_stream or include_semantic or include_tactics
        else None
    )
    tactics = _analyze_tactics(match, diagnostics, Path(assets_root)) if include_tactics else None
    if tactics is not None and diagnostics is not None:
        diagnostics.summary["tactics"] = tactics.summary()
    return ImportResult(
        match=match,
        zero_value_deaths=find_zero_value_deaths(match.units),
        stream_summary=diagnostics.summary if diagnostics is not None else None,
        tactics=tactics,
    )


def import_replay(
    replay_path: str | Path,
    database_path: str | Path,
    *,
    include_stream: bool = False,
    include_semantic: bool = False,
    include_tactics: bool = False,
    assets_root: str | Path = "assets",
) -> ImportResult:
    bundle = load_replay(replay_path)
    match = parse_match(bundle)
    diagnostics = (
        _stream_diagnostics(bundle, match, semantic=include_semantic or include_tactics)
        if include_stream or include_semantic or include_tactics
        else None
    )
    tactics = _analyze_tactics(match, diagnostics, Path(assets_root)) if include_tactics else None
    zero_value = find_zero_value_deaths(match.units)
    digest = bundle.sha256()
    with ReplayRepository(database_path) as repository, repository.atomic_import():
        existing = repository.get_match(match.fight_id)
        if existing and existing["replay_sha256"] == digest and tactics is None:
            has_semantic = repository.semantic_counts(match.fight_id)["entities"] > 0
            has_clock = existing["battle_start_stream_ms"] is not None
            if has_semantic or (has_clock and (diagnostics is None or diagnostics.semantic is None)):
                return ImportResult(match, zero_value, diagnostics.summary if diagnostics else None)
        repository.import_match(match, digest)
        repository.set_zero_value_flags(match.fight_id, {unit.net_id for unit in zero_value})
        if diagnostics is not None:
            if diagnostics.calibration is not None:
                repository.set_clock_calibration(match.fight_id, diagnostics.summary["clock"])
            if diagnostics.semantic is not None:
                diagnostics.summary["semantic"]["stored"] = repository.import_semantic(
                    match.fight_id, diagnostics.semantic, diagnostics.calibration
                )
            if tactics is not None:
                repository.import_tactics(
                    match.fight_id, tactics.opening, tactics.combat, tactics.roi,
                    diagnostics.calibration,
                    extra_diagnostics={
                        "mobility": tactics.mobility.as_dict(), "coverage": tactics.coverage,
                        "provenance": tactics.provenance, "economy": tactics.economy,
                        "scoot": tactics.scoot,
                    },
                    unit_sites=tactics.unit_sites,
                )
                diagnostics.summary["tactics"] = tactics.summary()
    return ImportResult(
        match, zero_value, diagnostics.summary if diagnostics is not None else None, tactics
    )
