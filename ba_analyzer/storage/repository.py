"""Small SQLite repository; no ORM or UI dependencies."""

from __future__ import annotations

import json
import math
from pathlib import Path
import sqlite3
from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from typing import Any

from ba_analyzer.analytics.combat import CombatAnalysis
from ba_analyzer.analytics.opening import OpeningAnalysis
from ba_analyzer.analytics.roi import ROIAnalysis
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord
from ba_analyzer.parser.semantic import SemanticParseResult, compact_positions


SCHEMA_VERSION = 8
ANALYSIS_VERSION = 6


class ReplayRepository:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA synchronous = NORMAL")
        current_version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
        if current_version > SCHEMA_VERSION:
            self.connection.close()
            raise RuntimeError(f"Database schema v{current_version} is newer than supported v{SCHEMA_VERSION}")
        self._atomic_import = False
        if current_version < SCHEMA_VERSION:
            schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
            self.connection.executescript(schema)
            with self.atomic_import():
                self._migrate_clock_columns()
                self._migrate_semantic_columns()
                self._migrate_engagement_columns()
                columns = {row[1] for row in self.connection.execute("PRAGMA table_info(engagement_events)")}
                if "detail_json" not in columns:
                    self.connection.execute("ALTER TABLE engagement_events ADD COLUMN detail_json TEXT")
                damage_columns = {row[1] for row in self.connection.execute("PRAGMA table_info(damage_events)")}
                if "attributed_shot_idx" not in damage_columns:
                    self.connection.execute("ALTER TABLE damage_events ADD COLUMN attributed_shot_idx INTEGER")
                self.connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def atomic_import(self):
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self._atomic_import = True
            try:
                yield
            finally:
                self._atomic_import = False

    def _transaction(self):
        return nullcontext() if self._atomic_import else self.connection

    def _migrate_clock_columns(self) -> None:
        """Non-destructive migration for databases created by schema version 1."""
        columns = {
            row[1] for row in self.connection.execute("PRAGMA table_info(matches)").fetchall()
        }
        additions = {
            "battle_start_stream_ms": "INTEGER",
            "clock_source": "TEXT",
            "stream_duration_s": "REAL",
            "clock_duration_delta_s": "REAL",
        }
        with self._transaction():
            for name, sql_type in additions.items():
                if name not in columns:
                    self.connection.execute(f"ALTER TABLE matches ADD COLUMN {name} {sql_type}")

    def _migrate_semantic_columns(self) -> None:
        columns = {
            row[1] for row in self.connection.execute("PRAGMA table_info(semantic_entities)").fetchall()
        }
        if "option_ids_json" not in columns:
            with self._transaction():
                self.connection.execute(
                    "ALTER TABLE semantic_entities ADD COLUMN option_ids_json TEXT NOT NULL DEFAULT '[]'"
                )

    def _migrate_engagement_columns(self) -> None:
        columns = {
            row[1] for row in self.connection.execute("PRAGMA table_info(engagements)").fetchall()
        }
        if "engagement_key" not in columns:
            with self._transaction():
                self.connection.execute(
                    "ALTER TABLE engagements ADD COLUMN engagement_key TEXT NOT NULL DEFAULT ''"
                )

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "ReplayRepository":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _relative_s(value: int | None, start: int | None) -> float | None:
        if value is None or start is None:
            return None
        return float(value - start)

    def import_match(self, match: MatchRecord, replay_sha256: str) -> None:
        """Idempotently replace one fight and its owned rows in one transaction."""
        with self._transaction():
            self.connection.execute("DELETE FROM matches WHERE fight_id = ?", (match.fight_id,))
            self.connection.execute(
                """
                INSERT INTO matches (
                    fight_id, replay_sha256, format_version, client_version, game_version,
                    map_id, map_name, map_scene, lobby_type, status, duration_s,
                    start_time_unix, end_time_unix, winner_team, victory_level,
                    elo_low, elo_high, replay_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    match.fight_id, replay_sha256, match.format_version, match.client_version,
                    match.game_version, match.map_id, match.map_name, match.map_scene,
                    match.lobby_type, match.status, match.duration_s, match.start_time_unix,
                    match.end_time_unix, match.winner_team, match.victory_level,
                    match.elo_low, match.elo_high, match.replay_path,
                ),
            )
            self.connection.executemany(
                """
                INSERT INTO match_players (
                    fight_id, player_id, team_id, slot_idx, name, country, country_id,
                    spec_ids_json, is_bot, online, deserter, elo_before, elo_after,
                    destruction, losses, objectives_captured, destruction_score,
                    losses_score, damage_dealt, damage_received, supply_used,
                    total_spawned_unit_score, total_refunded_unit_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        match.fight_id, p.player_id, p.team_id, p.slot_idx, p.name, p.country,
                        p.country_id, json.dumps(p.spec_ids), int(p.is_bot),
                        None if p.online is None else int(p.online), int(p.deserter),
                        p.elo_before, p.elo_after, p.destruction, p.losses,
                        p.objectives_captured, p.destruction_score, p.losses_score,
                        p.damage_dealt, p.damage_received, p.supply_used,
                        p.total_spawned_unit_score, p.total_refunded_unit_score,
                    )
                    for p in match.players
                ],
            )
            self.connection.executemany(
                """
                INSERT INTO unit_lifecycles (
                    fight_id, net_id, owner_player_id, unit_type_id, info_index,
                    option_ids_json, base_cost, supply_consumed, damage_dealt,
                    friendly_damage_dealt, damage_received, kill_count,
                    spawn_time_unix, death_time_unix, spawn_s, death_s, survival_s,
                    was_refunded, was_airdropped, self_destruction,
                    building_destroyed_count, remove_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        match.fight_id, u.net_id, u.owner_player_id, u.unit_type_id,
                        u.info_index, json.dumps(u.option_ids), u.cost, u.supply_consumed,
                        u.damage_dealt, u.friendly_damage_dealt, u.damage_received,
                        u.killed_count, u.spawn_time_unix, u.death_time_unix,
                        self._relative_s(u.spawn_time_unix, match.start_time_unix),
                        self._relative_s(u.death_time_unix, match.start_time_unix),
                        u.survival_s, int(u.was_refunded), int(u.was_airdropped),
                        int(u.self_destruction), u.building_destroyed_count, u.remove_reason,
                    )
                    for u in match.units
                ],
            )
            self.connection.executemany(
                """
                INSERT INTO unit_deaths (
                    fight_id, death_idx, time_unix, killer_net_id, victim_net_id
                ) VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (match.fight_id, index, d.time_unix, d.killer_net_id, d.victim_net_id)
                    for index, d in enumerate(match.unit_deaths)
                ],
            )

    def set_zero_value_flags(self, fight_id: int, net_ids: set[int]) -> None:
        """Store the current heuristic result without changing the source statistics."""
        with self._transaction():
            self.connection.execute(
                "UPDATE unit_lifecycles SET is_zero_value_death = 0 WHERE fight_id = ?",
                (fight_id,),
            )
            self.connection.executemany(
                """UPDATE unit_lifecycles SET is_zero_value_death = 1
                   WHERE fight_id = ? AND net_id = ?""",
                [(fight_id, net_id) for net_id in sorted(net_ids)],
            )

    def set_clock_calibration(self, fight_id: int, clock: Mapping[str, Any]) -> None:
        with self._transaction():
            self.connection.execute(
                """UPDATE matches SET battle_start_stream_ms = ?, clock_source = ?,
                   stream_duration_s = ?, clock_duration_delta_s = ? WHERE fight_id = ?""",
                (
                    clock["battle_start_stream_ms"], clock["source"],
                    clock.get("stream_duration_s"), clock.get("duration_delta_s"), fight_id,
                ),
            )

    def import_semantic(
        self,
        fight_id: int,
        semantic: SemanticParseResult,
        clock: ClockCalibration | None,
    ) -> dict[str, int]:
        """Replace semantic timelines with stationary-heartbeat compaction."""
        zero_ms = clock.battle_start_stream_ms if clock is not None else None

        def battle_s(stream_time_ms: int) -> float | None:
            return None if zero_ms is None else (stream_time_ms - zero_ms) / 1000.0

        position_count = 0
        with self._transaction():
            self.connection.execute("DELETE FROM semantic_entities WHERE fight_id = ?", (fight_id,))
            self.connection.execute("DELETE FROM objective_events WHERE fight_id = ?", (fight_id,))
            self.connection.execute("DELETE FROM shot_events WHERE fight_id = ?", (fight_id,))
            self.connection.execute("DELETE FROM damage_events WHERE fight_id = ?", (fight_id,))
            self.connection.execute("DELETE FROM status_samples WHERE fight_id = ?", (fight_id,))
            self.connection.executemany(
                """INSERT INTO semantic_entities (
                   fight_id, net_id, entity_kind, owner_player_id, unit_type_id,
                   option_ids_json, born_stream_ms, end_stream_ms, removal_reason_hex
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        fight_id, entity.net_id, entity.entity_kind, entity.owner_player_id,
                        entity.unit_type_id, json.dumps(entity.option_ids), entity.born_stream_ms, entity.end_stream_ms,
                        entity.removal_reason.hex() if entity.removal_reason is not None else None,
                    )
                    for entity in semantic.entities.values()
                ],
            )
            for entity in semantic.entities.values():
                samples = compact_positions(entity.positions)
                position_count += len(samples)
                self.connection.executemany(
                    """INSERT INTO semantic_positions (
                       fight_id, net_id, sample_idx, stream_time_ms, battle_s,
                       x, y, z, parent_net_id
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            fight_id, entity.net_id, index, sample.stream_time_ms,
                            battle_s(sample.stream_time_ms), sample.x, sample.y, sample.z,
                            sample.parent_net_id,
                        )
                        for index, sample in enumerate(samples)
                    ],
                )
            self.connection.executemany(
                """INSERT INTO objective_events (
                   fight_id, event_idx, stream_time_ms, battle_s, zone_id,
                   owner_team, player_id, taken
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        fight_id, index, event.stream_time_ms, battle_s(event.stream_time_ms),
                        event.zone_id, event.owner_team, event.player_id, int(event.taken),
                    )
                    for index, event in enumerate(semantic.objectives)
                ],
            )
            self.connection.executemany(
                """INSERT INTO shot_events (
                   fight_id, event_idx, stream_time_ms, battle_s, shooter_net_id,
                   ammo_id, target_net_id, target_x, target_y, target_z
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        fight_id, index, shot.stream_time_ms, battle_s(shot.stream_time_ms),
                        shot.shooter_net_id, shot.ammo_id, shot.target_net_id,
                        shot.target_point[0] if shot.target_point else None,
                        shot.target_point[1] if shot.target_point else None,
                        shot.target_point[2] if shot.target_point else None,
                    )
                    for index, shot in enumerate(semantic.shots)
                ],
            )
            self.connection.executemany(
                """INSERT INTO damage_events (
                   fight_id, event_idx, stream_time_ms, battle_s, victim_net_id,
                   amount, previous_health, current_health
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        fight_id, index, damage.stream_time_ms, battle_s(damage.stream_time_ms),
                        damage.victim_net_id, damage.amount, damage.previous_health,
                        damage.current_health,
                    )
                    for index, damage in enumerate(semantic.damages)
                ],
            )
            for entity in semantic.entities.values():
                for status_kind, samples in (
                    ("health", entity.health), ("stress", entity.stress),
                    ("supply", entity.supply_stock),
                ):
                    self.connection.executemany(
                        """INSERT INTO status_samples (
                           fight_id, net_id, status_kind, sample_idx,
                           stream_time_ms, battle_s, value
                           ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        [
                            (
                                fight_id, entity.net_id, status_kind, index,
                                sample.stream_time_ms, battle_s(sample.stream_time_ms), sample.value,
                            )
                            for index, sample in enumerate(samples)
                        ],
                    )
        return {
            "entities": len(semantic.entities),
            "positions": position_count,
            "objectives": len(semantic.objectives),
            "shots": len(semantic.shots),
            "damage_events": len(semantic.damages),
            "status_samples": sum(
                len(entity.health) + len(entity.stress) + len(entity.supply_stock)
                for entity in semantic.entities.values()
            ),
        }

    def semantic_counts(self, fight_id: int) -> dict[str, int]:
        return {
            "entities": int(self.connection.execute("SELECT COUNT(*) FROM semantic_entities WHERE fight_id = ?", (fight_id,)).fetchone()[0]),
            "positions": int(self.connection.execute("SELECT COUNT(*) FROM semantic_positions WHERE fight_id = ?", (fight_id,)).fetchone()[0]),
            "objectives": int(self.connection.execute("SELECT COUNT(*) FROM objective_events WHERE fight_id = ?", (fight_id,)).fetchone()[0]),
            "shots": int(self.connection.execute("SELECT COUNT(*) FROM shot_events WHERE fight_id = ?", (fight_id,)).fetchone()[0]),
            "damage_events": int(self.connection.execute("SELECT COUNT(*) FROM damage_events WHERE fight_id = ?", (fight_id,)).fetchone()[0]),
            "status_samples": int(self.connection.execute("SELECT COUNT(*) FROM status_samples WHERE fight_id = ?", (fight_id,)).fetchone()[0]),
        }

    def import_tactics(
        self,
        fight_id: int,
        opening: OpeningAnalysis,
        combat: CombatAnalysis,
        roi: ROIAnalysis,
        clock: ClockCalibration,
        *,
        extra_diagnostics: Mapping[str, Any] | None = None,
        unit_sites: Mapping[str, Any] | None = None,
    ) -> dict[str, int]:
        """Persist the versioned v0.1b analysis and its evidence references."""
        with self._transaction():
            for table in ("analysis_runs", "opening_summaries", "opening_purchases", "roi_estimates", "engagement_events", "engagements"):
                self.connection.execute(f"DELETE FROM {table} WHERE fight_id = ?", (fight_id,))
            self.connection.executemany(
                """INSERT INTO opening_summaries (
                   fight_id, player_id, total_cost, category_costs_json, style_tags_json, air_tax_json
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (
                        fight_id, player_id, summary.total_cost, json.dumps(summary.category_costs),
                        json.dumps(summary.style_tags), json.dumps(summary.air_tax.as_dict()),
                    )
                    for player_id, summary in opening.players.items()
                ],
            )
            purchases = [purchase for summary in opening.players.values() for purchase in summary.purchases]
            self.connection.executemany(
                """INSERT INTO opening_purchases (
                   fight_id, ghost_net_id, linked_unit_net_id, player_id, command_s, spawn_s,
                   unit_type_id, option_ids_json, unit_name, category, role, unit_kind,
                   cost, cost_source, x, map_z
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        fight_id, purchase.ghost_net_id, purchase.linked_unit_net_id,
                        purchase.player_id, purchase.command_s, purchase.spawn_s,
                        purchase.unit_type_id, json.dumps(purchase.option_ids), purchase.unit_name,
                        purchase.category, purchase.role, purchase.unit_kind, purchase.cost,
                        purchase.cost_source, purchase.x, purchase.map_z,
                    )
                    for purchase in purchases
                ],
            )
            for player_id, summary in opening.players.items():
                self.connection.execute(
                    "UPDATE match_players SET opening_style_tag = ? WHERE fight_id = ? AND player_id = ?",
                    (",".join(summary.style_tags), fight_id, player_id),
                )

            for item in combat.engagements:
                engagement = item.engagement
                alpha = engagement.team(0)
                bravo = engagement.team(1)
                detail = item.as_dict(clock)
                self.connection.execute(
                    """INSERT INTO engagements (
                       engagement_key, fight_id, start_s, end_s, center_x, center_z,
                       nearest_objective, alpha_value_committed, bravo_value_committed,
                       alpha_value_lost, bravo_value_lost, supply_burned,
                       objective_flipped_to, detail_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        engagement.engagement_id, fight_id,
                        clock.battle_time_s(engagement.start_stream_ms),
                        clock.battle_time_s(engagement.end_stream_ms),
                        engagement.center_x, engagement.center_z, item.nearest_objective,
                        alpha.committed_value if alpha else 0.0,
                        bravo.committed_value if bravo else 0.0,
                        alpha.lost_value if alpha else 0.0,
                        bravo.lost_value if bravo else 0.0,
                        item.supply_burned_kg, item.objective_flipped_to, json.dumps(detail),
                    ),
                )
                self.connection.executemany(
                    "INSERT INTO engagement_events (fight_id, engagement_key, event_id, event_type, detail_json) VALUES (?, ?, ?, ?, ?)",
                    [
                        (
                            fight_id, engagement.engagement_id, event.event_id, event.event_type,
                            json.dumps({
                                **asdict(event), "battle_s": clock.battle_time_s(event.stream_time_ms),
                                "map_x": event.x, "map_z": event.z,
                                "unit_net_id": event.actor_net_id, "target_net_id": event.victim_net_id,
                            }),
                        )
                        for event in engagement.events
                    ],
                )

            self.connection.executemany(
                """INSERT INTO roi_estimates (
                   fight_id, net_id, owner_player_id, cost, refund_value, supply_kg,
                   supply_cost_points, net_investment, reported_damage, direct_hp_damage,
                   direct_damage_value, confidence_weighted_direct_value,
                   residual_estimated_value, estimated_damage_value,
                   estimated_economic_roi, direct_economic_roi, attribution_coverage,
                   kill_count, kill_value, kill_participation, method, warnings_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        fight_id, value.net_id, value.owner_player_id, value.cost,
                        value.refund_value, value.supply_kg, value.supply_cost_points,
                        value.net_investment, value.reported_damage, value.direct_hp_damage,
                        value.direct_damage_value, value.confidence_weighted_direct_value,
                        value.residual_estimated_value, value.estimated_damage_value,
                        value.estimated_economic_roi, value.direct_economic_roi,
                        value.attribution_coverage, value.kill_count, value.kill_value,
                        value.kill_participation, value.method, json.dumps(value.warnings),
                    )
                    for value in roi.units.values()
                ],
            )
            self.connection.executemany(
                """UPDATE unit_lifecycles SET damage_value_dealt = ?, estimated_economic_roi = ?,
                   supply_consumed_cost = ?, refund_value = ?, kill_count = ?, kill_participation = ?
                   WHERE fight_id = ? AND net_id = ?""",
                [
                    (
                        value.estimated_damage_value, value.estimated_economic_roi,
                        value.supply_cost_points, value.refund_value, value.kill_count,
                        value.kill_participation, fight_id, value.net_id,
                    )
                    for value in roi.units.values()
                ],
            )
            self.connection.executemany(
                """UPDATE damage_events SET attacker_net_id = ?, attribution_confidence = ?,
                   attribution_method = 'nearest_targeted_shot', attributed_shot_idx = ?
                   WHERE fight_id = ? AND event_idx = ?""",
                [(item.attacker_net_id, item.confidence, item.shot_index, fight_id, item.damage_index)
                 for item in roi.attributions],
            )
            diagnostics = {
                **(extra_diagnostics or {}),
                "opening": {
                    "ghost_count": opening.ghost_count,
                    "linked_ghost_count": opening.linked_ghost_count,
                    "warnings": opening.warnings,
                    "air_window_s": opening.air_window_s,
                },
                "combat": combat.as_dict(clock)["diagnostics"],
                "roi": {
                    "attribution_count": len(roi.attributions),
                    "match_effective_damage_ratio": roi.match_effective_damage_ratio,
                    "match_value_per_hp": roi.match_value_per_hp,
                    "victims_over_cost_count": roi.victims_over_cost_count,
                    "uncapped_effective_damage_value": roi.uncapped_effective_damage_value,
                    "config": roi.config.__dict__,
                },
            }
            self.connection.execute(
                """INSERT INTO analysis_runs (
                   fight_id, analysis_version, opening_ghost_count, opening_linked_count,
                   engagement_count, roi_attribution_count, diagnostics_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    fight_id, ANALYSIS_VERSION, opening.ghost_count, opening.linked_ghost_count,
                    len(combat.engagements), len(roi.attributions), json.dumps(diagnostics),
                ),
            )
            if unit_sites is not None:
                self.connection.execute(
                    "INSERT INTO unit_site_reports(fight_id, report_json) VALUES (?, ?)",
                    (fight_id, json.dumps(unit_sites, allow_nan=False)),
                )
        return {
            "opening_purchases": len(purchases),
            "engagements": len(combat.engagements),
            "roi_units": len(roi.units),
            "roi_attributions": len(roi.attributions),
        }

    def get_opening(self, fight_id: int, player_id: int | None = None) -> dict[str, Any]:
        params: list[Any] = [fight_id]
        summary_filter = purchase_filter = ""
        if player_id is not None:
            summary_filter = " AND player_id = ?"
            purchase_filter = " AND player_id = ?"
            params.append(player_id)
        summaries = self.connection.execute(
            f"SELECT * FROM opening_summaries WHERE fight_id = ?{summary_filter} ORDER BY player_id",
            params,
        ).fetchall()
        purchases = self.connection.execute(
            f"SELECT * FROM opening_purchases WHERE fight_id = ?{purchase_filter} ORDER BY command_s, ghost_net_id",
            params,
        ).fetchall()
        summary_rows = []
        for row in summaries:
            item = dict(row)
            for key in ("category_costs_json", "style_tags_json", "air_tax_json"):
                item[key.removesuffix("_json")] = json.loads(item.pop(key))
            summary_rows.append(item)
        purchase_rows = []
        for row in purchases:
            item = dict(row)
            item["option_ids"] = json.loads(item.pop("option_ids_json"))
            purchase_rows.append(item)
        return {"summaries": summary_rows, "purchases": purchase_rows}

    def list_engagement_results(self, fight_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT detail_json FROM engagements WHERE fight_id = ? ORDER BY alpha_value_lost + bravo_value_lost DESC, start_s",
            (fight_id,),
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def get_engagement_result(self, fight_id: int, engagement_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT detail_json FROM engagements WHERE fight_id = ? AND engagement_key = ?",
            (fight_id, engagement_id),
        ).fetchone()
        if row is None:
            return None
        result = json.loads(row[0])
        events = self.connection.execute(
            """SELECT detail_json FROM engagement_events
               WHERE fight_id = ? AND engagement_key = ? AND detail_json IS NOT NULL""",
            (fight_id, engagement_id),
        )
        result["events"] = sorted(
            (json.loads(event[0]) for event in events),
            key=lambda event: (event["stream_time_ms"], event["event_id"]),
        )
        return result

    def list_roi_results(self, fight_id: int, player_id: int | None = None) -> list[dict[str, Any]]:
        if player_id is None:
            rows = self.connection.execute(
                """SELECT r.*, u.unit_type_id FROM roi_estimates r
                   JOIN unit_lifecycles u ON u.fight_id = r.fight_id AND u.net_id = r.net_id
                   WHERE r.fight_id = ? ORDER BY r.estimated_economic_roi DESC, r.net_id""",
                (fight_id,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                """SELECT r.*, u.unit_type_id FROM roi_estimates r
                   JOIN unit_lifecycles u ON u.fight_id = r.fight_id AND u.net_id = r.net_id
                   WHERE r.fight_id = ? AND r.owner_player_id = ?
                   ORDER BY r.estimated_economic_roi DESC, r.net_id""",
                (fight_id, player_id),
            ).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            item["warnings"] = json.loads(item.pop("warnings_json"))
            results.append(item)
        return results

    def list_roi_evidence(self, fight_id: int, net_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT d.event_idx AS damage_idx, d.victim_net_id, d.amount, d.battle_s,
                      d.attribution_confidence, d.attribution_method, s.event_idx AS shot_idx,
                      s.battle_s AS shot_s, s.ammo_id
               FROM damage_events d JOIN shot_events s
                   ON s.fight_id = d.fight_id AND s.event_idx = d.attributed_shot_idx
               WHERE d.fight_id = ? AND d.attacker_net_id = ?
               ORDER BY d.stream_time_ms, d.event_idx""",
            (fight_id, net_id),
        )
        return [dict(row) for row in rows]

    def get_analysis_run(self, fight_id: int) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM analysis_runs WHERE fight_id = ?", (fight_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["diagnostics"] = json.loads(result.pop("diagnostics_json"))
        return result

    def list_matches(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT m.*,
               (SELECT COUNT(*) FROM match_players p WHERE p.fight_id = m.fight_id) AS player_count,
               (SELECT COUNT(*) FROM unit_lifecycles u WHERE u.fight_id = m.fight_id) AS unit_count,
               (SELECT COUNT(*) FROM semantic_entities e WHERE e.fight_id = m.fight_id) AS semantic_entity_count
               FROM matches m ORDER BY m.imported_at DESC, m.fight_id DESC"""
        ).fetchall()
        return [dict(row) for row in rows]

    def positions_at(
        self,
        fight_id: int,
        battle_s: float,
        *,
        player_id: int | None = None,
        entity_kind: str = "Unit",
    ) -> list[dict[str, Any]]:
        match = self.get_match(fight_id)
        if match is None:
            raise KeyError(fight_id)
        zero_ms = match.get("battle_start_stream_ms")
        if zero_ms is None:
            return []
        stream_ms = round(zero_ms + battle_s * 1000)
        params: list[Any] = [stream_ms, fight_id, entity_kind, stream_ms, stream_ms, battle_s]
        owner_filter = ""
        if player_id is not None:
            owner_filter = " AND e.owner_player_id = ?"
            params.append(player_id)
        rows = self.connection.execute(
            f"""SELECT e.net_id, e.entity_kind, e.owner_player_id, e.unit_type_id,
                   r.stream_time_ms, r.battle_s, r.x, r.y, r.z
            FROM semantic_entities e
            JOIN semantic_positions r ON r.fight_id = e.fight_id AND r.net_id = e.net_id
               AND r.sample_idx = (
                   SELECT p.sample_idx FROM semantic_positions p
                   WHERE p.fight_id = e.fight_id AND p.net_id = e.net_id AND p.stream_time_ms <= ?
                   ORDER BY p.stream_time_ms DESC, p.sample_idx DESC LIMIT 1
               )
            LEFT JOIN unit_lifecycles u ON u.fight_id = e.fight_id AND u.net_id = e.net_id
            WHERE e.fight_id = ? AND e.entity_kind = ?
              AND e.born_stream_ms <= ? AND (e.end_stream_ms IS NULL OR e.end_stream_ms > ?)
              AND (u.remove_reason IS NULL OR u.remove_reason <> 'killed' OR u.death_s IS NULL OR u.death_s > ?)
              AND r.parent_net_id IS NULL AND r.x IS NOT NULL AND r.z IS NOT NULL
              {owner_filter}
            ORDER BY e.net_id""",
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def damage_in_window(self, fight_id: int, victim: int, center_ms: int, window_ms: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT event_idx, amount, stream_time_ms - ? AS delta_ms
               FROM damage_events
               WHERE fight_id = ? AND victim_net_id = ? AND stream_time_ms BETWEEN ? AND ?
               ORDER BY stream_time_ms, event_idx""",
            (center_ms, fight_id, victim, center_ms - window_ms, center_ms + window_ms),
        )
        return [
            {**row, "amount": row["amount"] if math.isfinite(row["amount"]) else None}
            for row in rows
        ]

    def unit_site_reports(self, fight_id: int, *, supply: bool = False,
                          loadouts: bool = False) -> tuple[list[dict[str, Any]], int]:
        """Read compact point evidence for comparable matches, counting unprocessed matches."""
        rows = self.connection.execute(
            """SELECT a.report_json, m.fight_id
               FROM matches ref JOIN matches m ON m.fight_id = ref.fight_id OR (
                    ref.map_scene <> '' AND ref.client_version <> ''
                    AND m.map_scene = ref.map_scene AND m.map_id = ref.map_id
                    AND m.client_version = ref.client_version)
               LEFT JOIN unit_site_reports a ON a.fight_id = m.fight_id
               WHERE ref.fight_id = ? ORDER BY m.fight_id""", (fight_id,),
        )
        reports = []
        missing = 0
        for row in rows:
            report = json.loads(row[0]) if row[0] else None
            # Before analysis v5 the cache contains only a single unfiltered site per unit.
            if (report is None or "supplies" not in report
                    or not supply and report["diagnostics"].get("catalog_unavailable")):
                missing += 1
            else:
                if loadouts:
                    configs = self.connection.execute(
                        "SELECT net_id, unit_type_id, option_ids_json FROM unit_lifecycles WHERE fight_id = ?",
                        (row[1],),
                    )
                    report["loadouts"] = {net: (typ, tuple(json.loads(opts))) for net, typ, opts in configs}
                reports.append(report)
        return reports, missing

    def supply_sites(self, fight_id: int) -> list[dict[str, Any]]:
        """Comparable sites, with pre-removal stock only for the selected match."""
        rows = self.connection.execute(
            """SELECT e.fight_id, e.net_id, e.owner_player_id, e.born_stream_ms,
                      e.end_stream_ms, e.removal_reason_hex,
                      (e.end_stream_ms - m.battle_start_stream_ms) / 1000.0 AS battle_s,
                      p.x, -p.z AS map_z, s.value AS stock_kg, s.stream_time_ms AS stock_stream_ms
               FROM matches ref
               JOIN matches m ON m.fight_id = ref.fight_id OR (
                    ref.map_scene <> '' AND ref.client_version <> ''
                    AND m.map_scene = ref.map_scene AND m.map_id = ref.map_id
                    AND m.client_version = ref.client_version)
               JOIN semantic_entities e ON e.fight_id = m.fight_id AND e.entity_kind = 'Supply'
               LEFT JOIN semantic_positions p
                 ON p.fight_id = e.fight_id AND p.net_id = e.net_id
                AND COALESCE(p.parent_net_id, 0) = 0
                AND p.sample_idx = (
                    SELECT a.sample_idx FROM semantic_positions a
                    WHERE a.fight_id = e.fight_id AND a.net_id = e.net_id
                      AND a.stream_time_ms >= e.born_stream_ms
                      AND (e.end_stream_ms IS NULL OR a.stream_time_ms <= e.end_stream_ms)
                    ORDER BY a.stream_time_ms DESC, a.sample_idx DESC LIMIT 1)
               LEFT JOIN status_samples s
                 ON e.fight_id = ref.fight_id AND s.fight_id = e.fight_id AND s.net_id = e.net_id
                AND s.status_kind = 'supply' AND s.sample_idx = (
                    SELECT b.sample_idx FROM status_samples b
                    WHERE b.fight_id = e.fight_id AND b.net_id = e.net_id
                      AND b.status_kind = 'supply' AND b.stream_time_ms < e.end_stream_ms
                    ORDER BY b.stream_time_ms DESC, b.sample_idx DESC LIMIT 1)
               WHERE ref.fight_id = ?""", (fight_id,),
        )
        return [dict(row) for row in rows]

    def death_timeline(self, fight_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """WITH timed AS (
                SELECT d.*, (d.time_unix - m.start_time_unix) AS battle_s,
                       (m.battle_start_stream_ms + (d.time_unix - m.start_time_unix) * 1000) AS stream_time_ms
                FROM unit_deaths d JOIN matches m ON m.fight_id = d.fight_id
                WHERE d.fight_id = ? AND d.time_unix IS NOT NULL
            )
            SELECT t.death_idx, t.time_unix, t.battle_s, t.stream_time_ms,
                   t.killer_net_id, t.victim_net_id,
                   killer.owner_player_id AS killer_player_id,
                   victim.owner_player_id AS victim_player_id,
                   victim.unit_type_id AS victim_unit_type_id,
                   victim.base_cost AS victim_cost,
                   killer.unit_type_id AS killer_unit_type_id,
                   p.x, p.y, p.z
            FROM timed t
            LEFT JOIN unit_lifecycles victim
              ON victim.fight_id = t.fight_id AND victim.net_id = t.victim_net_id
            LEFT JOIN unit_lifecycles killer
              ON killer.fight_id = t.fight_id AND killer.net_id = t.killer_net_id
            LEFT JOIN semantic_positions p
              ON p.fight_id = t.fight_id AND p.net_id = t.victim_net_id AND p.parent_net_id IS NULL
             AND p.sample_idx = (
                 SELECT p2.sample_idx FROM semantic_positions p2
                 WHERE p2.fight_id = t.fight_id AND p2.net_id = t.victim_net_id
                   AND p2.stream_time_ms <= t.stream_time_ms
                 ORDER BY p2.stream_time_ms DESC, p2.sample_idx DESC LIMIT 1
             )
            ORDER BY t.time_unix, t.death_idx""",
            (fight_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_objective_events(self, fight_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM objective_events WHERE fight_id = ? ORDER BY stream_time_ms, event_idx",
            (fight_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_match(self, fight_id: int) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM matches WHERE fight_id = ?", (fight_id,)).fetchone()
        return dict(row) if row else None

    def list_players(self, fight_id: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM match_players WHERE fight_id = ? ORDER BY team_id, slot_idx, player_id",
            (fight_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_units(self, fight_id: int, *, owner_player_id: int | None = None) -> list[dict[str, Any]]:
        if owner_player_id is None:
            rows = self.connection.execute(
                "SELECT * FROM unit_lifecycles WHERE fight_id = ? ORDER BY spawn_s, net_id",
                (fight_id,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                """SELECT * FROM unit_lifecycles
                   WHERE fight_id = ? AND owner_player_id = ? ORDER BY spawn_s, net_id""",
                (fight_id, owner_player_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_matches(self) -> int:
        return int(self.connection.execute("SELECT COUNT(*) FROM matches").fetchone()[0])
