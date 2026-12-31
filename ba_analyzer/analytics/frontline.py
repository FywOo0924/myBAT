"""Offline combined-arms and static coverage estimates for Broken Arrow replays."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from functools import lru_cache
import math
from typing import Any

from ba_analyzer.analytics.roi import ROIConfig, attribute_direct_damage
from ba_analyzer.parser.catalog import StaticCatalog
from ba_analyzer.parser.clock import ClockCalibration
from ba_analyzer.parser.model_parser import MatchRecord
from ba_analyzer.parser.semantic import EntityTimeline, PositionSample, SemanticParseResult
from ba_analyzer.terrain.loader import TerrainModel
from ba_analyzer.terrain.los import estimate_los


_ARMOR_ROLES = {"Main Battle Tank", "IFV", "Tank Destroyer", "Assault Infantry"}
_RECON_ROLES = {"Recon Infantry", "Scout Helicopter", "UAV/Drone", "Snipers"}
_SHORT_AA_ROLES = {"SHORAD AA", "MANPADS"}
_AA_ROLES = _SHORT_AA_ROLES | {"Long-range SAM"}
_INFILTRATION_ROLES = {"Recon Infantry", "Special Forces", "Snipers"}
_COVERAGE_ASSUMPTIONS = (
    "Static terrain and structure bake with canopy attenuation. Smoke, building destruction and garrison sight are omitted.",
    "Weapon range and line of sight estimate physical coverage. Game spotting, ammunition, reloading, resupply and weapon readiness are unknown.",
    "Coverage is sampled around an occupied anchor. Gaps and associations apply to this modeled location and time.",
)
_SUPPORT_ASSUMPTIONS = (
    "Support roles use friendly units with fresh world positions during the pre-loss observation window.",
    "Proximity estimates combined-arms support. Actual spotting, firing and weapon readiness are unknown.",
)


@dataclass(frozen=True)
class FrontlineConfig:
    high_value_cost: int = 150
    support_lookback_s: int = 30
    support_sample_step_s: int = 5
    max_position_age_s: float = 6.0
    recon_support_m: float = 550.0
    shorad_support_m: float = 600.0
    infantry_support_m: float = 350.0
    coverage_sample_step_s: int = 5
    min_gap_s: int = 15
    activity_radius_m: float = 550.0
    corridor_max_m: float = 2200.0
    corridor_min_m: float = 350.0
    road_snap_radius_m: float = 160.0
    loss_link_radius_m: float = 425.0
    low_air_height_m: float = 35.0
    high_air_height_m: float = 175.0

    def __post_init__(self) -> None:
        if any(not math.isfinite(value) or value <= 0 for value in asdict(self).values()):
            raise ValueError("Frontline thresholds must be finite and positive")
        if self.corridor_min_m >= self.corridor_max_m:
            raise ValueError("Corridor minimum distance must be below the maximum")


@dataclass(frozen=True)
class FrontlineAlert:
    player_id: int | None
    alert_type: str
    start_s: float
    end_s: float
    x: float
    z: float
    severity: str
    detail: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__}


@dataclass(frozen=True)
class FrontlineAnalysis:
    alerts: tuple[FrontlineAlert, ...]
    unit_flags: dict[int, str]
    diagnostics: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "alerts": [alert.as_dict() for alert in self.alerts],
            "unit_flags": self.unit_flags,
            "diagnostics": self.diagnostics,
        }


@dataclass(frozen=True)
class _Unit:
    net_id: int
    player_id: int
    team_id: int | None
    name: str
    category: str
    role: str
    kind: str
    cost: int
    eye_m: float
    vision_m: float | None
    air_ranges: tuple[tuple[float, float, float], ...] | None

    @property
    def recon(self) -> bool:
        return self.category == "Recon" or self.role in _RECON_ROLES

    @property
    def air(self) -> bool:
        return self.category in {"Air", "Helicopters"} or self.kind in {"Helicopter", "Plane"}

    @property
    def identified(self) -> bool:
        return bool(self.role and self.kind)


@dataclass(frozen=True)
class _Position:
    sample: PositionSample | None
    index: int | None
    state: str

    @property
    def xy(self) -> tuple[float, float] | None:
        return self.sample.map_xz if self.sample and self.state == "located" else None

    def evidence(self) -> dict[str, Any]:
        return {
            "position_state": self.state,
            "position_sample_idx": self.index,
            "position_stream_ms": self.sample.stream_time_ms if self.sample else None,
        }


class _Tracks:
    """Replay positions and lifecycle evidence used for both diagnostics."""

    def __init__(self, match: MatchRecord, semantic: SemanticParseResult, clock: ClockCalibration, max_age_ms: float):
        self.entities = {net_id: item for net_id, item in semantic.entities.items() if item.entity_kind == "Unit"}
        self.max_age_ms = max_age_ms
        self.positions = {
            net_id: sorted(enumerate(entity.positions), key=lambda item: item[1].stream_time_ms)
            for net_id, entity in self.entities.items()
        }
        self.times = {net_id: [sample.stream_time_ms for _, sample in values] for net_id, values in self.positions.items()}
        self.terminal_health_ms = {
            net_id: _terminal_health(entity) for net_id, entity in self.entities.items()
        }
        self.model_spawns: dict[int, int] = {}
        self.model_deaths: dict[int, int] = {}
        if clock.fight_start_unix is not None:
            for unit in match.units:
                if unit.spawn_time_unix is not None:
                    self.model_spawns[unit.net_id] = clock.unix_to_stream_ms(unit.spawn_time_unix)
                if unit.death_time_unix is not None:
                    self.model_deaths[unit.net_id] = clock.unix_to_stream_ms(unit.death_time_unix)
            for death in match.unit_deaths:
                if death.time_unix is not None:
                    self.model_deaths[death.victim_net_id] = clock.unix_to_stream_ms(death.time_unix)

    def active(self, unit: _Unit, time_ms: int) -> bool:
        net_id = unit.net_id
        entity = self.entities.get(net_id)
        if entity is None:
            start_ms = self.model_spawns.get(net_id)
            end_ms = self.model_deaths.get(net_id)
            return (start_ms is None or time_ms >= start_ms) and (end_ms is None or time_ms < end_ms)
        if time_ms < entity.born_stream_ms:
            return False
        model_end = self.model_deaths.get(net_id)
        if model_end is not None and model_end < entity.born_stream_ms:
            model_end = None
        return all(
            end_ms is None or time_ms < end_ms
            for end_ms in (model_end, self.terminal_health_ms[net_id], entity.end_stream_ms)
        )

    def position(self, net_id: int, time_ms: int) -> _Position:
        cursor = bisect_right(self.times.get(net_id, ()), time_ms) - 1
        if cursor < 0:
            return _Position(None, None, "position_missing")
        index, sample = self.positions[net_id][cursor]
        if time_ms - sample.stream_time_ms > self.max_age_ms:
            return _Position(sample, index, "position_stale")
        if sample.parent_net_id is not None:
            state = "parented_to_unit" if sample.parent_net_id in self.entities else "parented_position_unknown"
            return _Position(sample, index, state)
        point = sample.map_xz
        if point is None or not all(math.isfinite(coordinate) for coordinate in point):
            return _Position(sample, index, "position_unresolved")
        return _Position(sample, index, "located")

    def loss_time(self, net_id: int) -> tuple[int, str] | None:
        model_end = self.model_deaths.get(net_id)
        entity = self.entities.get(net_id)
        if model_end is not None and (entity is None or entity.born_stream_ms <= model_end):
            return model_end, "model_death_clock"
        health = self.terminal_health_ms.get(net_id)
        if health is not None:
            return health, "stream_terminal_health"
        return None


def _terminal_health(entity: EntityTimeline) -> int | None:
    time = None
    for sample in reversed(entity.health):
        if sample.value > 0:
            break
        time = sample.stream_time_ms
    return time


def _number(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return number if math.isfinite(number) and number >= 0 else default


def unit_configuration(unit: dict[str, Any], option_ids: tuple[int, ...]) -> tuple[Any, Any]:
    vision, weapons = unit.get("vision"), unit.get("weapons")
    options = []
    custom_loadout = False
    selected = set(option_ids)
    for slot in unit.get("mods", []):
        items = slot.get("opts", [])
        default = next((item for item in items if item["id"] == slot.get("def")), items[0] if items else {})
        option = next((item for item in items if item["id"] in selected), default)
        if option and option is not default:
            custom_loadout = True
        options.append(option)
    if custom_loadout:
        for option in options:
            if "vis" in option:
                vision = option["vis"]
        replacement = next((option for option in reversed(options) if option.get("rep")), None)
        if replacement is not None:
            weapons = replacement.get("w", [])
        elif "baseW" in unit or any("w" in option for option in options):
            weapons = list(unit.get("baseW", []))
            for option in options:
                weapons.extend(option.get("w", []))
    return vision, weapons


def _unit_book(match: MatchRecord, tracks: _Tracks, catalog: StaticCatalog) -> dict[int, _Unit]:
    teams = {player.player_id: player.team_id for player in match.players}
    units = {unit.net_id: unit for unit in match.units}
    result = {}
    for net_id in units.keys() | tracks.entities.keys():
        model = units.get(net_id)
        entity = tracks.entities.get(net_id)
        unit_type = model.unit_type_id if model else entity.unit_type_id
        player_id = model.owner_player_id if model else entity.owner_player_id
        options = model.option_ids if model else entity.option_ids
        raw = catalog.units.get(unit_type, {})
        vision, weapons = unit_configuration(raw, options)
        vision_m = _number(vision[0]) if isinstance(vision, (list, tuple)) and vision else None
        air_ranges = None
        if isinstance(weapons, list):
            air_ranges = tuple(
                (_number(weapon.get("min")), _number(radius[1]), _number(radius[2]))
                for weapon in weapons
                if isinstance(radius := weapon.get("r"), (tuple, list)) and len(radius) >= 3
            )
        result[net_id] = _Unit(
            net_id, player_id, teams.get(player_id), catalog.unit_name(unit_type),
            str(raw.get("cat") or ""), str(raw.get("role") or ""), str(raw.get("type") or ""),
            model.cost if model else (catalog.deployment_cost(unit_type, options) or 0),
            max(1.6, _number(raw.get("h"))), vision_m, air_ranges,
        )
    return result


@dataclass(frozen=True)
class _Loss:
    event_id: str
    time_ms: int
    xy: tuple[float, float]
    victim: _Unit
    attacker: _Unit | None
    source: str
    amount: float | None = None
    shot_event_id: str | None = None
    attribution_confidence: float | None = None

    @property
    def profile(self) -> str | None:
        attacker = self.attacker
        if attacker is None or attacker.team_id is None or attacker.team_id == self.victim.team_id:
            return None
        if attacker.kind == "Helicopter" or attacker.category == "Helicopters":
            return "aa_low"
        if attacker.air:
            return "aa_high"
        if attacker.kind == "Infantry" and attacker.role in _INFILTRATION_ROLES:
            return "recon"
        return None

    def evidence(self, clock: ClockCalibration) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "stream_time_ms": self.time_ms,
            "battle_s": clock.battle_time_s(self.time_ms),
            "timestamp_source": self.source,
            "x": self.xy[0],
            "z": self.xy[1],
            "victim_net_id": self.victim.net_id,
            "victim_name": self.victim.name,
            "player_id": self.victim.player_id,
            "attacker_net_id": self.attacker.net_id if self.attacker else None,
            "attacker_name": self.attacker.name if self.attacker else None,
            "attacker_role": self.attacker.role if self.attacker else None,
            "loss_cost": self.victim.cost if self.amount is None else None,
            "damage_hp": self.amount,
            "shot_event_id": self.shot_event_id,
            "attribution_confidence": self.attribution_confidence,
        }


def _losses(match, semantic, tracks, units) -> tuple[list[_Loss], int]:
    losses = []
    unlocated = 0
    model_deaths = {death.victim_net_id: i for i, death in enumerate(match.unit_deaths)}
    death_sources = [(index, item.victim_net_id, item.killer_net_id) for index, item in enumerate(match.unit_deaths)]
    death_sources.extend(
        (None, unit.net_id, None)
        for unit in match.units
        if unit.remove_reason == "killed" and unit.net_id not in model_deaths
    )
    refunded = {unit.net_id for unit in match.units if unit.was_refunded}
    for index, victim_id, attacker_id in death_sources:
        victim = units.get(victim_id)
        if victim is None or victim_id in refunded or victim.team_id is None or victim.air:
            continue
        stamp = tracks.loss_time(victim_id)
        if stamp is None:
            unlocated += 1
            continue
        time_ms, source = stamp
        position = tracks.position(victim_id, time_ms)
        if position.xy is None:
            unlocated += 1
            continue
        event_id = f"death:{index:06d}" if index is not None else f"lifecycle_death:{victim_id}"
        losses.append(_Loss(event_id, time_ms, position.xy, victim, units.get(attacker_id), source))
    for attribution in attribute_direct_damage(match, semantic, ROIConfig()):
        damage = semantic.damages[attribution.damage_index]
        victim = units.get(damage.victim_net_id)
        attacker = units.get(attribution.attacker_net_id)
        if victim is None or victim.team_id is None or victim.air or attacker is None:
            continue
        pos = tracks.position(victim.net_id, damage.stream_time_ms).xy
        if pos is None:
            continue
        loss = _Loss(
            f"damage:{attribution.damage_index:06d}", damage.stream_time_ms, pos, victim, attacker,
            "stream_damage", damage.amount, f"shot:{attribution.shot_index:06d}", round(attribution.confidence, 3),
        )
        if loss.profile:
            losses.append(loss)
    return sorted(losses, key=lambda loss: (loss.time_ms, loss.event_id)), unlocated


def _named_unit(unit: _Unit, position: _Position, distance: float | None) -> dict[str, Any]:
    return {
        "net_id": unit.net_id,
        "player_id": unit.player_id,
        "unit_name": unit.name,
        "role": unit.role,
        "distance_m": round(distance, 1) if distance is not None else None,
        **position.evidence(),
    }


def _support_observation(loss, time_ms, tracks, units, thresholds) -> dict[str, Any]:
    origin = tracks.position(loss.victim.net_id, time_ms)
    evidence: dict[str, list] = {role: [] for role in thresholds}
    states = {role: "unknown" if origin.xy is None else "absent" for role in thresholds}
    for unit in units:
        if origin.xy is None:
            break
        roles = []
        if unit.recon:
            roles.append("recon")
        if unit.role in _SHORT_AA_ROLES:
            roles.append("shorad")
        if unit.kind == "Infantry":
            roles.append("infantry")
        if not roles and not unit.identified:
            roles.extend(thresholds)
        if not roles:
            continue
        position = tracks.position(unit.net_id, time_ms)
        if position.state == "parented_to_unit":
            continue
        distance = math.dist(origin.xy, position.xy) if position.xy is not None else None
        for role in roles:
            if distance is not None and distance > 1.5 * thresholds[role]:
                continue
            in_range = distance <= thresholds[role] if distance is not None else None
            evidence[role].append({**_named_unit(unit, position, distance), "in_effective_radius": in_range})
            if in_range is False:
                continue
            if unit.identified and distance is not None:
                states[role] = "present"
            elif states[role] != "present":
                states[role] = "unknown"
    result = {}
    for role, nearby in evidence.items():
        nearby.sort(key=lambda item: (item["distance_m"] is None, item["distance_m"] or 0, item["net_id"]))
        result[role] = {"status": states[role], "threshold_m": thresholds[role], "nearby_units": nearby[:8]}
    return {"stream_time_ms": time_ms, "victim_position": origin.evidence(), "support": result}


def _combined_arms(losses, units_by_team, tracks, clock, config):
    alerts = []
    flags = {}
    reviewed = 0
    thresholds = {"recon": config.recon_support_m, "shorad": config.shorad_support_m, "infantry": config.infantry_support_m}
    for loss in losses:
        victim = loss.victim
        if loss.amount is not None or victim.role not in _ARMOR_ROLES or victim.cost < config.high_value_cost:
            continue
        reviewed += 1
        offsets = range(0, config.support_lookback_s + 1, config.support_sample_step_s)
        observations = []
        victim_entity = tracks.entities.get(victim.net_id)
        for offset in reversed(tuple(offsets)):
            time_ms = loss.time_ms - offset * 1000
            if victim_entity is None or time_ms < victim_entity.born_stream_ms:
                continue
            friends = (
                unit for unit in units_by_team[victim.team_id]
                if unit.net_id != victim.net_id and tracks.active(unit, time_ms)
            )
            observations.append(_support_observation(loss, time_ms, tracks, friends, thresholds))
        support = {}
        for role in thresholds:
            checks = [item["support"][role] for item in observations]
            recent_states = [check["status"] for check in checks[-2:]]
            state = recent_states[-1] if recent_states else "unknown"
            if state == "absent" and "unknown" in recent_states:
                state = "unknown"
            nearby = {}
            for check in reversed(checks):
                for item in check["nearby_units"]:
                    nearby.setdefault(item["net_id"], item)
            support[role] = {
                "status": state, "threshold_m": thresholds[role], "nearby_units": list(nearby.values()),
                "observation_counts": dict(Counter(check["status"] for check in checks)),
            }
        missing = [role for role, row in support.items() if row["status"] == "absent"]
        if len(missing) < 2:
            flags[victim.net_id] = "support_unknown" if any(row["status"] == "unknown" for row in support.values()) else "support_observed"
            continue
        flags[victim.net_id] = "lone_tank_death"
        alerts.append(FrontlineAlert(
            victim.player_id, "lone_tank_death", clock.battle_time_s(observations[0]["stream_time_ms"]),
            clock.battle_time_s(loss.time_ms), *loss.xy, "high" if len(missing) == 3 else "medium",
            {
                "kind": "rule_inference", "team_id": victim.team_id, "victim_net_id": victim.net_id,
                "victim_name": victim.name, "victim_cost": victim.cost,
                "killer_net_id": loss.attacker.net_id if loss.attacker else None,
                "trigger_event_ids": [loss.event_id], "support": support, "observations": observations,
                "losses": [loss.evidence(clock)], "missing_roles": missing,
                "confidence": "medium" if len(observations) > 1 else "low",
                "assumptions": list(_SUPPORT_ASSUMPTIONS),
            },
        ))
    return alerts, flags, reviewed


@dataclass(frozen=True)
class _Anchor:
    name: str
    kind: str
    xy: tuple[float, float]
    team_id: int | None = None


def _anchors(map_info, terrain, losses, config) -> list[_Anchor]:
    objectives = []
    for zone in (map_info or {}).get("objectives", []):
        outline = zone.get("outline", [])
        if outline:
            x = sum(point[0] for point in outline) / len(outline)
            z = sum(point[1] for point in outline) / len(outline)
            objectives.append(_Anchor(str(zone["name"]), "objective", (x, z)))
    if not objectives and terrain:
        objectives = [_Anchor(name, "objective", (x, z)) for name, x, z in terrain.objectives]
    anchors = list(objectives)
    pairs: set[tuple[str, str]] = set()
    for objective in objectives:
        neighbors = [
            (math.dist(objective.xy, other.xy), other.name, other)
            for other in objectives if other is not objective
        ]
        for distance, _, nearby in sorted(neighbors, key=lambda neighbor: neighbor[:2])[:2]:
            pair = tuple(sorted((objective.name, nearby.name)))
            if pair in pairs or not config.corridor_min_m <= distance <= config.corridor_max_m:
                continue
            pairs.add(pair)
            midpoint = tuple((a + b) / 2 for a, b in zip(objective.xy, nearby.xy))
            road = terrain.nearest_road(*midpoint, config.road_snap_radius_m) if terrain else None
            anchors.append(_Anchor(
                " / ".join(pair), "road_corridor" if road else "objective_approach", road or midpoint,
            ))
    for loss in losses:
        if loss.amount is not None or not loss.profile:
            continue
        if any(
            anchor.team_id in {loss.victim.team_id, None}
            and math.dist(anchor.xy, loss.xy) <= config.loss_link_radius_m
            for anchor in anchors
        ):
            continue
        anchors.append(_Anchor(f"Loss site {loss.event_id}", "loss_location", loss.xy, loss.victim.team_id))
    return anchors


@dataclass(frozen=True)
class _CoverageProfile:
    name: str
    role: str
    target_height_m: float
    range_index: int | None


def _estimated_cover(profile, point, snapshot, trace_ray) -> dict[str, Any]:
    candidates = []
    reasons: Counter[str] = Counter()
    covered = False
    uncertain = False
    for unit, position in snapshot:
        distance = math.dist(point, position.xy) if position.xy is not None else None
        if profile.range_index is None:
            ranges = ((0.0, unit.vision_m),) if unit.vision_m is not None else None
        else:
            ranges = tuple(
                (weapon[0], weapon[profile.range_index]) for weapon in unit.air_ranges
                if weapon[profile.range_index] > 0
            ) if unit.air_ranges is not None else None

        ray = None
        if distance is not None and ranges is not None and not any(distance <= maximum for _, maximum in ranges):
            reason = "out_of_range"
        elif not unit.identified:
            reason = "unit_role_unknown"
        elif distance is None:
            reason = position.state
        elif ranges is None:
            reason = "range_unknown"
        else:
            world_y = position.sample.y if unit.air and position.sample else None
            ray = trace_ray(position.xy, point, unit.eye_m, profile.target_height_m, world_y)
            if ray.status == "blocked":
                reason = f"{ray.blocker}_blocked"
            elif ray.status == "unknown":
                reason = ray.reason or "los_unknown"
            else:
                effective = ray.effective_distance_m
                if not any(minimum <= effective <= maximum for minimum, maximum in ranges):
                    reason = "effective_range_exceeded"
                else:
                    reason = "modeled_cover"
                    covered = True

        reasons[reason] += 1
        if reason not in {"out_of_range", "terrain_blocked", "structure_blocked", "effective_range_exceeded", "modeled_cover"}:
            uncertain = True
        candidates.append((unit, position, distance, ranges, reason, ray))
        if covered:
            break
    candidates.sort(key=lambda item: (
        item[4] != "modeled_cover", item[2] is None, item[2] or 0, item[0].net_id,
    ))
    status = "estimated_covered" if covered else ("unknown" if uncertain else "estimated_gap")
    evidence = []
    for unit, position, distance, ranges, reason, ray in candidates[:6]:
        detail = {**_named_unit(unit, position, distance), "ranges_m": ranges, "reason": reason}
        if ray is not None:
            detail["los"] = ray.as_dict()
        evidence.append(detail)
    return {"status": status, "reasons": dict(reasons) or {"no_active_specialists": 1}, "candidates": evidence}


@dataclass
class _Window:
    anchor_idx: int
    team_id: int
    profile: _CoverageProfile
    start_ms: int
    end_ms: int
    start_sample: dict[str, Any]
    end_sample: dict[str, Any]
    player_ids: set[int] = field(default_factory=set)
    activity_net_ids: set[int] = field(default_factory=set)
    sample_count: int = 0
    recovery_sample: dict[str, Any] | None = None
    previous_sample: dict[str, Any] | None = None


def _coverage(anchors, units_by_team, tracks, clock, config, terrain, duration_s):
    @lru_cache(maxsize=32_768)
    def trace_ray(start, end, observer_height, target_height, world_y):
        return estimate_los(
            terrain, start, end, observer_height_m=observer_height,
            target_height_m=target_height, observer_world_y=world_y,
        )

    profiles = (
        _CoverageProfile("aa_low", "aa", config.low_air_height_m, 1),
        _CoverageProfile("aa_high", "aa", config.high_air_height_m, 2),
        _CoverageProfile("recon", "recon", 2.0, None),
    )
    states = {profile.name: Counter() for profile in profiles}
    step_ms = config.coverage_sample_step_s * 1000
    min_gap_ms = config.min_gap_s * 1000
    start_ms = clock.battle_start_stream_ms
    end_ms = clock.stream_end_ms or start_ms + round(duration_s * 1000)
    previous: dict[tuple[int, int, str], dict[str, Any]] = {}
    active_windows: dict[tuple[int, int, str], _Window] = {}
    windows = []
    for time_ms in range(start_ms, end_ms + 1, step_ms):
        for team_id, units in sorted(units_by_team.items()):
            snapshot = [(unit, tracks.position(unit.net_id, time_ms)) for unit in units if tracks.active(unit, time_ms)]
            ground = [(unit, position.xy) for unit, position in snapshot if not unit.air and position.xy is not None]
            aa, recon = [], []
            for unit, position in snapshot:
                if position.state == "parented_to_unit":
                    continue
                if unit.role in _AA_ROLES or not unit.identified:
                    aa.append((unit, position))
                if unit.recon or not unit.identified:
                    recon.append((unit, position))
            role_snapshots = {"aa": aa, "recon": recon}
            for index, anchor in enumerate(anchors):
                if anchor.team_id is not None and team_id != anchor.team_id:
                    continue
                activity = [unit for unit, xy in ground if math.dist(anchor.xy, xy) <= config.activity_radius_m]
                for profile in profiles:
                    key = (index, team_id, profile.name)
                    sample = (
                        _estimated_cover(profile, anchor.xy, role_snapshots[profile.role], trace_ray)
                        if activity else {"status": "inactive"}
                    )
                    sample["stream_time_ms"] = time_ms
                    state = sample["status"]
                    states[profile.name][state] += 1
                    if state == "estimated_gap":
                        window = active_windows.get(key)
                        if window is None:
                            window = _Window(index, team_id, profile, time_ms, time_ms, sample, sample, previous_sample=previous.get(key))
                            active_windows[key] = window
                        window.end_ms = time_ms
                        window.end_sample = sample
                        window.sample_count += 1
                        window.player_ids.update(unit.player_id for unit in activity)
                        window.activity_net_ids.update(unit.net_id for unit in activity)
                    elif key in active_windows:
                        window = active_windows.pop(key)
                        if window.end_ms - window.start_ms >= min_gap_ms:
                            window.recovery_sample = sample
                            windows.append(window)
                    previous[key] = sample
    windows.extend(window for window in active_windows.values() if window.end_ms - window.start_ms >= min_gap_ms)
    return windows, {name: dict(counter) for name, counter in states.items()}


def _coverage_alerts(windows, anchors, losses, tracks, terrain, clock, config):
    matched: dict[int, list[_Loss]] = defaultdict(list)
    by_profile: dict[tuple[int, str], list[tuple[int, _Window]]] = defaultdict(list)
    for index, window in enumerate(windows):
        by_profile[window.team_id, window.profile.name].append((index, window))
    for loss in losses:
        if not loss.profile:
            continue
        options = []
        for index, window in by_profile[loss.victim.team_id, loss.profile]:
            if window.start_ms <= loss.time_ms <= window.end_ms:
                distance = math.dist(anchors[window.anchor_idx].xy, loss.xy)
                if distance <= config.loss_link_radius_m:
                    options.append((distance, index))
        if options:
            matched[min(options)[1]].append(loss)

    alerts = []
    for index, window in enumerate(windows):
        anchor = anchors[window.anchor_idx]
        linked = matched[index]
        evidence = [
            {**loss.evidence(clock), "anchor_distance_m": round(math.dist(anchor.xy, loss.xy), 1)}
            for loss in linked
        ]
        trigger_ids = [identifier for loss in linked for identifier in (loss.event_id, loss.shot_event_id) if identifier is not None]
        removal_evidence = []
        previous = window.previous_sample or {}
        for candidate in previous.get("candidates", []):
            if candidate["reason"] != "modeled_cover":
                continue
            net_id = candidate["net_id"]
            stamp = tracks.loss_time(net_id)
            entity = tracks.entities.get(net_id)
            if stamp is None and entity is not None and entity.end_stream_ms is not None:
                stamp = entity.end_stream_ms, "stream_removal"
            if stamp is not None and previous["stream_time_ms"] < stamp[0] <= window.start_ms:
                removal_evidence.append({
                    "net_id": net_id, "unit_name": candidate["unit_name"], "stream_time_ms": stamp[0],
                    "battle_s": clock.battle_time_s(stamp[0]), "source": stamp[1],
                })
        alert_type = "recon_blackout" if window.profile.role == "recon" else ("aa_gap_breach" if linked else "aa_gap")
        alerts.append(FrontlineAlert(
            None, alert_type, clock.battle_time_s(window.start_ms), clock.battle_time_s(window.end_ms),
            *anchor.xy, "high" if any(loss.amount is None for loss in linked) else "medium",
            {
                "kind": "model_estimate", "team_id": window.team_id, "coverage_role": window.profile.role,
                "coverage_profile": window.profile.name, "target_height_m": window.profile.target_height_m,
                "anchor_name": anchor.name, "anchor_kind": anchor.kind, "player_ids": sorted(window.player_ids),
                "activity_net_ids": sorted(window.activity_net_ids), "trigger_event_ids": list(dict.fromkeys(trigger_ids)),
                "provider_removals": removal_evidence,
                "losses": evidence, "confidence": "medium" if terrain and terrain.structures is not None and terrain.landcover is not None else "low",
                "assumptions": list(_COVERAGE_ASSUMPTIONS), "sample_count": window.sample_count,
                "start_sample": window.start_sample, "end_sample": window.end_sample,
                "previous_sample": window.previous_sample, "next_sample": window.recovery_sample,
                "recovery_sample": (
                    window.recovery_sample if window.recovery_sample and window.recovery_sample["status"] == "estimated_covered" else None
                ),
            },
        ))
    return alerts


def analyze_frontline(
    match: MatchRecord,
    semantic: SemanticParseResult,
    catalog: StaticCatalog,
    clock: ClockCalibration,
    *,
    map_info: dict[str, Any] | None = None,
    terrain: TerrainModel | None = None,
    config: FrontlineConfig | None = None,
) -> FrontlineAnalysis:
    """Estimate team support at costly losses and coverage around map anchors."""
    config = config or FrontlineConfig()
    tracks = _Tracks(match, semantic, clock, config.max_position_age_s * 1000)
    units = _unit_book(match, tracks, catalog)
    units_by_team = defaultdict(list)
    for unit in sorted(units.values(), key=lambda item: item.net_id):
        if unit.team_id is not None:
            units_by_team[unit.team_id].append(unit)

    losses, unlocated = _losses(match, semantic, tracks, units)
    cooperation, flags, reviewed = _combined_arms(losses, units_by_team, tracks, clock, config)
    anchors = _anchors(map_info, terrain, losses, config)
    windows, sample_states = _coverage(anchors, units_by_team, tracks, clock, config, terrain, match.duration_s)
    alerts = cooperation + _coverage_alerts(windows, anchors, losses, tracks, terrain, clock, config)
    alerts.sort(key=lambda alert: (alert.start_s, alert.alert_type, alert.x, alert.z, alert.detail["team_id"]))
    diagnostics = {
        "terrain": terrain.diagnostics() if terrain else {"status": "unavailable", "asset_fingerprints": {}},
        "catalog_game_version": catalog.game_version,
        "replay_game_version": match.game_version,
        "catalog_unidentified_units": sum(not unit.identified for unit in units.values()),
        "missing_unit_tracks": sum(net_id not in tracks.entities for net_id in units),
        "reviewed_armor_losses": reviewed,
        "unlocated_ground_losses": unlocated,
        "loss_timestamp_sources": dict(Counter(loss.source for loss in losses if loss.amount is None)),
        "anchor_counts": dict(Counter(anchor.kind for anchor in anchors)),
        "coverage_sample_states": sample_states,
        "config": asdict(config),
        "assumptions": {"combined_arms": list(_SUPPORT_ASSUMPTIONS), "coverage": list(_COVERAGE_ASSUMPTIONS)},
    }
    return FrontlineAnalysis(tuple(alerts), flags, diagnostics)
