"""Normalize replay JSON documents into stable, storage-friendly records."""

from __future__ import annotations

import base64
import binascii
import math
from dataclasses import dataclass
from typing import Any

from .archive import ReplayBundle, ReplayFormatError


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _unix_time(value: Any) -> int | None:
    result = _as_int(value)
    return result if result > 0 else None


def decode_u8_array(value: Any) -> tuple[int, ...]:
    """Decode the base64 byte arrays used for specs and other compact fields."""
    if value in (None, ""):
        return ()
    if isinstance(value, list):
        return tuple(_as_int(item) & 0xFF for item in value)
    try:
        return tuple(base64.b64decode(str(value), validate=True))
    except (binascii.Error, ValueError) as exc:
        raise ReplayFormatError(f"Invalid base64 byte array: {value!r}") from exc


@dataclass(frozen=True)
class PlayerRecord:
    player_id: int
    name: str
    team_id: int
    slot_idx: int | None
    country: str
    country_id: int | None
    spec_ids: tuple[int, ...]
    is_bot: bool
    online: bool | None
    deserter: bool
    elo_before: float | None
    elo_after: float | None
    destruction: int
    losses: int
    objectives_captured: int
    destruction_score: int
    losses_score: int
    damage_dealt: float
    damage_received: float
    supply_used: float
    total_spawned_unit_score: int
    total_refunded_unit_score: int
    supply_from_allies: float | None = None
    supply_by_allies: float | None = None
    supply_reported: bool = True


@dataclass(frozen=True)
class UnitRecord:
    net_id: int
    owner_player_id: int
    unit_type_id: int
    info_index: int
    option_ids: tuple[int, ...]
    cost: int
    spawn_time_unix: int | None
    death_time_unix: int | None
    was_refunded: bool
    was_airdropped: bool
    damage_dealt: float
    friendly_damage_dealt: float
    damage_received: float
    supply_consumed: float
    killed_count: int
    self_destruction: bool
    building_destroyed_count: int
    combat_totals_known: bool = True
    supply_reported: bool = True

    @property
    def remove_reason(self) -> str:
        if self.was_refunded:
            return "refunded"
        if self.death_time_unix is not None:
            return "killed"
        return "survived"

    @property
    def survival_s(self) -> float | None:
        if self.spawn_time_unix is None or self.death_time_unix is None:
            return None
        lifetime = self.death_time_unix - self.spawn_time_unix
        return float(lifetime) if lifetime >= 0 else None


@dataclass(frozen=True)
class UnitDeathRecord:
    time_unix: int | None
    killer_net_id: int
    victim_net_id: int


@dataclass(frozen=True)
class MatchRecord:
    fight_id: int
    replay_path: str
    format_version: int
    client_version: str
    game_version: str
    map_id: int
    map_name: str
    map_scene: str
    lobby_type: str
    status: str
    duration_s: float
    start_time_unix: int | None
    end_time_unix: int | None
    winner_team: int | None
    victory_level: int | None
    elo_low: float | None
    elo_high: float | None
    players: tuple[PlayerRecord, ...]
    units: tuple[UnitRecord, ...]
    unit_deaths: tuple[UnitDeathRecord, ...]

    def player(self, player_id: int) -> PlayerRecord:
        for player in self.players:
            if player.player_id == player_id:
                return player
        raise KeyError(player_id)


def _team_id(value: Any) -> int | None:
    if value == "Alpha":
        return 0
    if value == "Bravo":
        return 1
    if value in (0, 1):
        return int(value)
    return None


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _supply_value(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        amount = _optional_float(value)
    except OverflowError:
        return None
    return amount if amount is not None and math.isfinite(amount) and amount >= 0 else None


def _unit_data_by_net_id(fight_data: dict[str, Any]) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for owner_key, player_data in fight_data.items():
        if not isinstance(player_data, dict):
            continue
        unit_data = player_data.get("UnitData", {})
        if not isinstance(unit_data, dict):
            continue
        for net_key, data in unit_data.items():
            net_id = _as_int(net_key, -1)
            if net_id < 0 or not isinstance(data, dict):
                continue
            if net_id in result:
                raise ReplayFormatError(f"Unit {net_id} occurs in multiple players' UnitData")
            result[net_id] = data
    return result


def parse_match(bundle: ReplayBundle) -> MatchRecord:
    """Merge players, summary, fight statistics, unit info and kill relations."""
    metadata = bundle.metadata
    model = bundle.replay_model
    try:
        details = model["Details"]
        fight = details["FightStatistic"]
        unit_infos = details["UnitInfos"]
        units = details["Units"]
    except (KeyError, TypeError) as exc:
        raise ReplayFormatError("replay_model.json lacks the expected Details structure") from exc
    if not isinstance(fight, dict) or not isinstance(unit_infos, list) or not isinstance(units, dict):
        raise ReplayFormatError("Invalid fight statistic or unit table types")

    lobby_players_raw = bundle.players.get("players", [])
    if not isinstance(lobby_players_raw, list):
        raise ReplayFormatError("players.json: players must be a list")
    lobby_players = {
        _as_int(item.get("Id", item.get("id")), -1): item
        for item in lobby_players_raw
        if isinstance(item, dict)
    }
    participants_raw = model.get("Summary", {}).get("Participants", [])
    participants = {
        _as_int(item.get("Id"), -1): item
        for item in participants_raw
        if isinstance(item, dict)
    }
    fight_data = fight.get("Data", {})
    if not isinstance(fight_data, dict):
        raise ReplayFormatError("FightStatistic.Data must be an object")

    player_ids = set(lobby_players) | set(participants) | {
        _as_int(key, -1) for key in fight_data
    }
    player_ids.discard(-1)
    players: list[PlayerRecord] = []
    for player_id in sorted(player_ids):
        lobby = lobby_players.get(player_id, {})
        summary = participants.get(player_id, {})
        stats = fight_data.get(str(player_id), {})
        team = _team_id(stats.get("TeamId"))
        if team is None:
            team = _team_id(summary.get("TeamSide"))
        if team is None:
            team = _team_id(lobby.get("teamSide"))
        if team is None:
            raise ReplayFormatError(f"Cannot determine team for player {player_id}")
        slot = lobby.get("slotIdx")
        supply = _supply_value(stats.get("SupplyPointsConsumed"))
        players.append(
            PlayerRecord(
                player_id=player_id,
                name=str(stats.get("Name") or summary.get("Name") or lobby.get("name") or player_id),
                team_id=team,
                slot_idx=_as_int(slot) if slot is not None else None,
                country=str(lobby.get("country") or ""),
                country_id=_as_int(summary["Country"]) if summary.get("Country") is not None else None,
                spec_ids=decode_u8_array(summary.get("Specs")),
                is_bot=bool(summary.get("IsBot", lobby.get("isBot", False))),
                online=bool(lobby["online"]) if "online" in lobby else None,
                deserter=bool(stats.get("Deserter", lobby.get("deserter", False))),
                elo_before=_optional_float(stats.get("OldRating", summary.get("OldRating"))),
                elo_after=_optional_float(stats.get("NewRating", summary.get("NewRating"))),
                destruction=_as_int(stats.get("Destruction", summary.get("Destructions"))),
                losses=_as_int(stats.get("Losses", summary.get("Losses"))),
                objectives_captured=_as_int(stats.get("ObjectivesCaptured", summary.get("ObjectivesCaptured"))),
                destruction_score=_as_int(stats.get("DestructionScore")),
                losses_score=_as_int(stats.get("LossesScore")),
                damage_dealt=_as_float(stats.get("DamageDealt")),
                damage_received=_as_float(stats.get("DamageReceived")),
                supply_used=supply or 0.0,
                supply_reported=supply is not None,
                supply_from_allies=_supply_value(stats.get("SupplyPointsConsumedFromAllies")),
                supply_by_allies=_supply_value(stats.get("SupplyPointsConsumedByAllies")),
                total_spawned_unit_score=_as_int(stats.get("TotalSpawnedUnitScore")),
                total_refunded_unit_score=_as_int(stats.get("TotalRefundedUnitScore")),
            )
        )

    unit_data = _unit_data_by_net_id(fight_data)
    unit_records: list[UnitRecord] = []
    seen_net_ids: set[int] = set()
    for net_key, unit in units.items():
        if not isinstance(unit, dict):
            continue
        net_id = _as_int(unit.get("NetId", net_key), -1)
        info_index = _as_int(unit.get("InfoIndex"), -1)
        if net_id < 0 or not 0 <= info_index < len(unit_infos):
            raise ReplayFormatError(f"Invalid unit reference for net_id {net_key!r}")
        if net_id in seen_net_ids:
            raise ReplayFormatError(f"Duplicate NetId {net_id} in Details.Units")
        seen_net_ids.add(net_id)
        info = unit_infos[info_index]
        stats = unit_data.get(net_id, {})
        raw_options = info.get("Options")
        if raw_options is None:
            raw_options = stats.get("OptionIds") or []
        if not isinstance(raw_options, (list, tuple)):
            raise ReplayFormatError(f"Unit {net_id} options must be an array or null")
        consumed = _supply_value(stats.get("TotalSupplyPointsConsumed"))
        unit_records.append(
            UnitRecord(
                net_id=net_id,
                owner_player_id=_as_int(unit.get("ClientId", stats.get("ClientId")), -1),
                unit_type_id=_as_int(info.get("UnitId", stats.get("Id")), -1),
                info_index=info_index,
                option_ids=tuple(_as_int(item) for item in raw_options),
                cost=_as_int(info.get("Cost", stats.get("Cost"))),
                spawn_time_unix=_unix_time(stats.get("SpawnTime")),
                death_time_unix=_unix_time(stats.get("DeathTime")),
                was_refunded=bool(stats.get("WasRefunded", False)),
                was_airdropped=bool(stats.get("WasAirdropped", False)),
                damage_dealt=_as_float(stats.get("TotalDamageDealt")),
                friendly_damage_dealt=_as_float(stats.get("TotalDamageFriendlyFireDealt")),
                damage_received=_as_float(stats.get("TotalDamageReceived")),
                supply_consumed=consumed or 0.0,
                supply_reported=consumed is not None,
                killed_count=_as_int(stats.get("KilledCount")),
                self_destruction=bool(stats.get("SelfDestruction", False)),
                building_destroyed_count=_as_int(stats.get("BuildingDestroyedCount")),
                combat_totals_known=(
                    _optional_float(stats.get("TotalDamageDealt")) is not None
                    and _optional_float(stats.get("KilledCount")) is not None
                ),
            )
        )
    unit_records.sort(key=lambda item: (item.spawn_time_unix or 0, item.net_id))

    deaths: list[UnitDeathRecord] = []
    for item in details.get("UnitDeaths", []):
        if isinstance(item, dict):
            deaths.append(
                UnitDeathRecord(
                    time_unix=_unix_time(item.get("Time")),
                    killer_net_id=_as_int(item.get("KillerNetId"), -1),
                    victim_net_id=_as_int(item.get("VictimNetId"), -1),
                )
            )

    start_time = _unix_time(fight.get("StartTime"))
    end_time = _unix_time(fight.get("EndTime"))
    winner = model.get("WinnerTeam", fight.get("WinnerTeam"))
    victory = model.get("VictoryLevel", fight.get("VictoryLevel"))
    return MatchRecord(
        fight_id=bundle.fight_id,
        replay_path=str(bundle.path),
        format_version=bundle.format_version,
        client_version=str(model.get("ClientVersion") or ""),
        game_version=str(bundle.manifest.get("gameVersion") or ""),
        map_id=_as_int(metadata.get("mapId", model.get("MapId")), -1),
        map_name=str(metadata.get("mapName") or ""),
        map_scene=str(metadata.get("mapSceneName") or ""),
        lobby_type=str(metadata.get("lobbyType") or model.get("LobbyType") or ""),
        status=str(metadata.get("status") or ""),
        duration_s=_as_float(metadata.get("matchDurationSeconds", model.get("Duration"))),
        start_time_unix=start_time,
        end_time_unix=end_time,
        winner_team=_as_int(winner) if winner is not None else None,
        victory_level=_as_int(victory) if victory is not None else None,
        elo_low=_optional_float(model.get("EloLow")),
        elo_high=_optional_float(model.get("EloHigh")),
        players=tuple(players),
        units=tuple(unit_records),
        unit_deaths=tuple(deaths),
    )
