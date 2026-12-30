"""Opening build orders and first-two-minute air exchange (features 2.1/2.3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord
from ba_analyzer.parser.semantic import EntityTimeline, SemanticParseResult


@dataclass(frozen=True)
class OpeningConfig:
    start_s: float = -60.0
    end_s: float = 180.0
    air_window_s: float = 120.0
    max_spawn_link_s: float = 15.0
    max_air_spawn_link_s: float = 120.0


@dataclass(frozen=True)
class OpeningPurchase:
    ghost_net_id: int
    linked_unit_net_id: int | None
    player_id: int
    command_s: float
    unit_type_id: int
    option_ids: tuple[int, ...]
    unit_name: str
    category: str
    role: str
    unit_kind: str
    cost: int
    cost_source: str
    spawn_s: float | None
    x: float | None
    map_z: float | None


@dataclass(frozen=True)
class AirTax:
    fixed_wing_cost: int = 0
    helicopter_cost: int = 0
    fixed_wing_loss_cost: int = 0
    helicopter_loss_cost: int = 0
    air_kill_value: int = 0
    air_sorties: int = 0
    air_losses: int = 0
    transport_helicopter_sorties: int = 0
    transport_helicopter_losses: int = 0
    unmatched_air_purchases: int = 0
    unknown_transport_outcomes: int = 0

    @property
    def net_exchange(self) -> int:
        return self.air_kill_value - self.fixed_wing_loss_cost - self.helicopter_loss_cost

    @property
    def transport_survival_rate(self) -> float | None:
        observed = self.transport_helicopter_sorties - self.unknown_transport_outcomes
        return 1.0 - self.transport_helicopter_losses / observed if observed else None

    def as_dict(self) -> dict[str, Any]:
        return {
            **{key: getattr(self, key) for key in self.__dataclass_fields__},
            "net_exchange": self.net_exchange,
            "transport_survival_rate": self.transport_survival_rate,
            "interpretation": "Kill/loss exchange only; transport survival is not proof of passenger survival or escort success.",
        }


@dataclass(frozen=True)
class PlayerOpening:
    player_id: int
    total_cost: int
    purchases: tuple[OpeningPurchase, ...]
    category_costs: dict[str, int]
    style_tags: tuple[str, ...]
    air_tax: AirTax


@dataclass(frozen=True)
class OpeningAnalysis:
    start_s: float
    end_s: float
    players: dict[int, PlayerOpening]
    ghost_count: int
    linked_ghost_count: int
    warnings: tuple[str, ...] = field(default_factory=tuple)
    air_window_s: float = 120.0

    @property
    def link_rate(self) -> float:
        return self.linked_ghost_count / self.ghost_count if self.ghost_count else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "start_s": self.start_s,
            "end_s": self.end_s,
            "air_window_s": self.air_window_s,
            "window_note": "Purchases use the opening window; air kills/losses use only the air outcome window.",
            "ghost_count": self.ghost_count,
            "linked_ghost_count": self.linked_ghost_count,
            "link_rate": self.link_rate,
            "warnings": self.warnings,
            "players": {
                str(player_id): {
                    "total_cost": opening.total_cost,
                    "category_costs": opening.category_costs,
                    "style_tags": opening.style_tags,
                    "air_tax": opening.air_tax.as_dict(),
                    "purchases": [purchase.__dict__ for purchase in opening.purchases],
                }
                for player_id, opening in self.players.items()
            },
        }


def _style_tags(purchases: list[OpeningPurchase], category_costs: dict[str, int]) -> tuple[str, ...]:
    total = sum(purchase.cost for purchase in purchases)
    if total <= 0:
        return ()
    role_cost: dict[str, int] = {}
    role_count: dict[str, int] = {}
    for purchase in purchases:
        role_cost[purchase.role] = role_cost.get(purchase.role, 0) + purchase.cost
        role_count[purchase.role] = role_count.get(purchase.role, 0) + 1
    tags: list[str] = []
    fighter_cost = role_cost.get("Fighter", 0)
    helicopter_cost = category_costs.get("Helicopters", 0)
    if fighter_cost >= 100:
        tags.append("air_superiority_ticket")
    if helicopter_cost >= 150 and helicopter_cost / total >= 0.20:
        tags.append("helicopter_opening")
    mobility_cost = role_cost.get("APC/Transport", 0) + role_cost.get("IFV", 0)
    if mobility_cost / total >= 0.25 and helicopter_cost / total < 0.40:
        tags.append("mechanized_mobility")
    mbt_cost = role_cost.get("Main Battle Tank", 0)
    if mbt_cost >= 300 or (mbt_cost >= 200 and role_count.get("Main Battle Tank", 0) >= 2):
        tags.append("heavy_armor")
    if category_costs.get("Recon", 0) / total >= 0.20:
        tags.append("recon_forward")
    artillery_cost = role_cost.get("Self-Propelled Artillery", 0) + role_cost.get("MLRS", 0)
    if artillery_cost >= 150:
        tags.append("artillery_support")
    if category_costs.get("Air", 0) == 0 and helicopter_cost == 0:
        tags.append("no_air_ticket")
    return tuple(tags)


def analyze_opening(
    match: MatchRecord,
    semantic: SemanticParseResult,
    catalog: StaticCatalog,
    clock: ClockCalibration,
    config: OpeningConfig = OpeningConfig(),
) -> OpeningAnalysis:
    units = {unit.net_id: unit for unit in match.units}
    actual = {entity.net_id: entity for entity in semantic.entities.values() if entity.entity_kind == "Unit"}
    ghosts = [
        entity for entity in semantic.entities.values()
        if entity.entity_kind == "GhostRoot" and entity.unit_type_id is not None
        and config.start_s <= clock.battle_time_s(entity.born_stream_ms) <= config.end_s
    ]
    ghosts.sort(key=lambda entity: (entity.born_stream_ms, entity.net_id))
    purchases_by_player: dict[int, list[OpeningPurchase]] = {player.player_id: [] for player in match.players}
    linked_count = 0
    unmatched_static_cost = 0
    unknown_owners = 0
    used_actual: set[int] = set()

    for ghost in ghosts:
        if ghost.owner_player_id not in purchases_by_player:
            unknown_owners += 1
            continue
        unit_type = int(ghost.unit_type_id or 0)
        meta = catalog.unit_meta(unit_type)
        position = ghost.positions[0].map_xz if ghost.positions else None
        candidates: list[tuple[float, UnitRecordLike, EntityTimeline]] = []
        for net_id, entity in actual.items():
            if net_id in used_actual:
                continue
            model = units.get(net_id)
            if model is None or model.owner_player_id != ghost.owner_player_id:
                continue
            if model.unit_type_id != unit_type or model.option_ids != ghost.option_ids:
                continue
            delta_s = (entity.born_stream_ms - ghost.born_stream_ms) / 1000.0
            is_air = meta.get("category") in {"Air", "Helicopters"}
            is_deployment = clock.battle_time_s(ghost.born_stream_ms) < 0
            # GhostRoot is a deployment/order location, not the real spawn point.
            # Link one-to-one by player/configuration/time; never use spatial distance.
            max_delay = config.max_air_spawn_link_s if is_air or is_deployment else config.max_spawn_link_s
            if not 0 <= delta_s <= max_delay:
                continue
            candidates.append((delta_s, model, entity))
        linked_model = None
        linked_entity = None
        if candidates:
            _, linked_model, linked_entity = min(candidates, key=lambda item: (item[0], item[1].net_id))
            linked_count += 1
            used_actual.add(linked_model.net_id)
            cost = linked_model.cost
            cost_source = "replay_linked"
        else:
            config_matches = [
                unit for unit in match.units
                if unit.owner_player_id == ghost.owner_player_id
                and unit.unit_type_id == unit_type and unit.option_ids == ghost.option_ids
            ]
            if config_matches:
                cost = config_matches[0].cost
                cost_source = "replay_same_config_unlinked"
            else:
                cost = catalog.deployment_cost(unit_type, ghost.option_ids) or 0
                cost_source = "static_estimate"
                unmatched_static_cost += 1
        spawn_s = clock.battle_time_s(linked_entity.born_stream_ms) if linked_entity is not None else None
        purchases_by_player[ghost.owner_player_id].append(OpeningPurchase(
            ghost_net_id=ghost.net_id,
            linked_unit_net_id=linked_model.net_id if linked_model is not None else None,
            player_id=ghost.owner_player_id,
            command_s=clock.battle_time_s(ghost.born_stream_ms),
            unit_type_id=unit_type,
            option_ids=ghost.option_ids,
            unit_name=str(meta["name"]),
            category=str(meta.get("category") or "Unknown"),
            role=str(meta.get("role") or "Unknown"),
            unit_kind=str(meta.get("type") or "Unknown"),
            cost=cost,
            cost_source=cost_source,
            spawn_s=spawn_s,
            x=position[0] if position else None,
            map_z=position[1] if position else None,
        ))

    deaths = match.unit_deaths
    players: dict[int, PlayerOpening] = {}
    for player in match.players:
        purchases = purchases_by_player[player.player_id]
        category_costs: dict[str, int] = {}
        for purchase in purchases:
            category_costs[purchase.category] = category_costs.get(purchase.category, 0) + purchase.cost
        air_ids = {
            purchase.linked_unit_net_id: purchase for purchase in purchases
            if purchase.linked_unit_net_id is not None and purchase.category in {"Air", "Helicopters"}
            and purchase.command_s <= config.air_window_s
            and purchase.spawn_s is not None and purchase.spawn_s <= config.air_window_s
        }
        air_kill_value = 0
        for death in deaths:
            if death.time_unix is None or match.start_time_unix is None:
                continue
            if not 0 <= death.time_unix - match.start_time_unix <= config.air_window_s:
                continue
            if death.killer_net_id in air_ids and death.victim_net_id in units:
                air_kill_value += units[death.victim_net_id].cost
        fixed_cost = helicopter_cost = fixed_loss = helicopter_loss = 0
        losses = transport_sorties = transport_losses = unmatched_air = unknown_transport = 0
        for purchase in purchases:
            if purchase.category not in {"Air", "Helicopters"} or purchase.command_s > config.air_window_s:
                continue
            if purchase.category == "Air":
                fixed_cost += purchase.cost
            else:
                helicopter_cost += purchase.cost
            if purchase.role == "Transport Helicopter":
                transport_sorties += 1
            if purchase.linked_unit_net_id not in air_ids:
                unmatched_air += int(purchase.linked_unit_net_id is None)
                unknown_transport += int(purchase.role == "Transport Helicopter")
                continue
            unit = units[purchase.linked_unit_net_id]
            died_early = bool(
                unit.death_time_unix is not None and match.start_time_unix is not None
                and 0 <= unit.death_time_unix - match.start_time_unix <= config.air_window_s
            )
            if died_early:
                losses += 1
                if purchase.category == "Air":
                    fixed_loss += purchase.cost
                else:
                    helicopter_loss += purchase.cost
                if purchase.role == "Transport Helicopter":
                    transport_losses += 1
        air_tax = AirTax(
            fixed_wing_cost=fixed_cost,
            helicopter_cost=helicopter_cost,
            fixed_wing_loss_cost=fixed_loss,
            helicopter_loss_cost=helicopter_loss,
            air_kill_value=air_kill_value,
            air_sorties=len(air_ids),
            air_losses=losses,
            transport_helicopter_sorties=transport_sorties,
            transport_helicopter_losses=transport_losses,
            unmatched_air_purchases=unmatched_air,
            unknown_transport_outcomes=unknown_transport,
        )
        players[player.player_id] = PlayerOpening(
            player_id=player.player_id,
            total_cost=sum(purchase.cost for purchase in purchases),
            purchases=tuple(purchases),
            category_costs=category_costs,
            style_tags=_style_tags(purchases, category_costs),
            air_tax=air_tax,
        )
    warnings = []
    if unmatched_static_cost:
        warnings.append(f"{unmatched_static_cost} GhostRoot purchases have no replay cost match; static estimates are included")
    if ghosts and linked_count / len(ghosts) < 0.8:
        warnings.append("GhostRoot-to-unit link rate is below 80%; inspect canceled commands or matching thresholds")
    if unknown_owners:
        warnings.append(f"{unknown_owners} GhostRoot records belong to unknown players and were excluded")
    return OpeningAnalysis(
        config.start_s, config.end_s, players, len(ghosts), linked_count,
        tuple(warnings), config.air_window_s,
    )


# Structural alias used only for type checkers; runtime remains the canonical UnitRecord.
from ba_analyzer.parser.model_parser import UnitRecord as UnitRecordLike
