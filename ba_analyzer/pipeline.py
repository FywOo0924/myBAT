"""Application-level replay import pipeline shared by CLI and future web API."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ba_analyzer.analytics.combat import CombatAnalysis, analyze_combat
from ba_analyzer.analytics.opening import OpeningAnalysis, analyze_opening
from ba_analyzer.analytics.roi import ROIAnalysis, analyze_roi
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

    def summary(self) -> dict[str, int]:
        return {
            "opening_purchases": sum(len(item.purchases) for item in self.opening.players.values()),
            "engagements": len(self.combat.engagements),
            "roi_units": len(self.roi.units),
            "roi_attributions": len(self.roi.attributions),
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


def _analyze_tactics(
    bundle: ReplayBundle,
    match: MatchRecord,
    diagnostics: _StreamDiagnostics | None,
) -> TacticsResult:
    if diagnostics is None or diagnostics.semantic is None or diagnostics.calibration is None:
        raise ValueError("Tactical analysis requires semantic events and a calibrated battle clock")
    try:
        map_info = MapLibrary().get(match.map_scene).info
    except (FileNotFoundError, KeyError, ValueError):
        map_info = None
    catalog = StaticCatalog().load()
    return TacticsResult(
        opening=analyze_opening(match, diagnostics.semantic, catalog, diagnostics.calibration),
        combat=analyze_combat(
            match, diagnostics.semantic, diagnostics.calibration, map_info=map_info
        ),
        roi=analyze_roi(match, diagnostics.semantic, catalog),
    )


def inspect_replay(
    path: str | Path,
    *,
    include_stream: bool = False,
    include_semantic: bool = False,
    include_tactics: bool = False,
) -> ImportResult:
    bundle = load_replay(path)
    match = parse_match(bundle)
    diagnostics = (
        _stream_diagnostics(bundle, match, semantic=include_semantic or include_tactics)
        if include_stream or include_semantic or include_tactics
        else None
    )
    tactics = _analyze_tactics(bundle, match, diagnostics) if include_tactics else None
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
) -> ImportResult:
    bundle = load_replay(replay_path)
    match = parse_match(bundle)
    diagnostics = (
        _stream_diagnostics(bundle, match, semantic=include_semantic or include_tactics)
        if include_stream or include_semantic or include_tactics
        else None
    )
    tactics = _analyze_tactics(bundle, match, diagnostics) if include_tactics else None
    zero_value = find_zero_value_deaths(match.units)
    with ReplayRepository(database_path) as repository:
        repository.import_match(match, bundle.sha256())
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
                )
                diagnostics.summary["tactics"] = tactics.summary()
    return ImportResult(
        match, zero_value, diagnostics.summary if diagnostics is not None else None, tactics
    )
