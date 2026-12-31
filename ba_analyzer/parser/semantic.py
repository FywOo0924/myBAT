"""First semantic replay layer: spawns, transforms, removals and objectives.

Coordinates remain Unity ``(x, y, z)`` throughout this module.  A root map
position is ``(x, -z)`` in BAX-compatible map assets.  Parented local transforms
are explicitly marked and are never presented as resolved world positions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import struct
from typing import Iterable

from .model_parser import MatchRecord
from .stream_parser import StreamRecord, iter_session_records
from .wire import WireFields, WireFormatError, WireReader


class SemanticFormatError(ValueError):
    pass


class UnsupportedSpawnKind(ValueError):
    def __init__(self, entity_kind: str):
        self.entity_kind = entity_kind
        super().__init__(f"Spawn class {entity_kind!r} is outside the current semantic scope")


@dataclass(frozen=True)
class SpawnRecord:
    stream_time_ms: int
    entity_kind: str
    net_id: int
    owner_player_id: int
    unit_type_id: int | None
    position: tuple[float, float, float]
    option_ids: tuple[int, ...] = ()
    initial_health: float | None = None
    initial_stress: float | None = None
    initial_supply: float | None = None
    missile_descriptor: bytes | None = None


@dataclass(frozen=True)
class MissileLaunch:
    stream_time_ms: int
    missile_net_id: int
    shooter_net_id: int
    owner_player_id: int
    ammo_id: int


@dataclass(frozen=True)
class ShotRecord:
    stream_time_ms: int
    shooter_net_id: int
    ammo_id: int
    target_net_id: int | None
    target_point: tuple[float, float, float] | None


@dataclass(frozen=True)
class DamageRecord:
    stream_time_ms: int
    victim_net_id: int
    amount: float
    previous_health: float
    current_health: float


@dataclass(frozen=True)
class StatusSample:
    stream_time_ms: int
    value: float


@dataclass(frozen=True)
class ValueUpdate:
    net_id: int
    values: tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class TransformUpdate:
    net_id: int
    components: tuple[float | None, ...]
    parent_net_id: int | None


@dataclass(frozen=True)
class RemovalRecord:
    stream_time_ms: int
    net_id: int
    reason: bytes | None


@dataclass(frozen=True)
class ObjectiveRecord:
    stream_time_ms: int
    zone_id: int
    owner_team: int | None
    player_id: int
    taken: bool


@dataclass(frozen=True)
class PositionSample:
    stream_time_ms: int
    x: float | None
    y: float | None
    z: float | None
    parent_net_id: int | None = None

    @property
    def is_local(self) -> bool:
        return self.parent_net_id is not None

    @property
    def map_xz(self) -> tuple[float, float] | None:
        if self.is_local or self.x is None or self.z is None:
            return None
        return (self.x, -self.z)


@dataclass
class EntityTimeline:
    net_id: int
    entity_kind: str
    owner_player_id: int
    unit_type_id: int | None
    born_stream_ms: int
    end_stream_ms: int | None = None
    removal_reason: bytes | None = None
    option_ids: tuple[int, ...] = ()
    positions: list[PositionSample] = field(default_factory=list)
    health: list[StatusSample] = field(default_factory=list)
    stress: list[StatusSample] = field(default_factory=list)
    supply_stock: list[StatusSample] = field(default_factory=list)

    @property
    def last_position(self) -> PositionSample | None:
        return self.positions[-1] if self.positions else None


@dataclass(frozen=True)
class SemanticIssue:
    stream_time_ms: int
    message_type: int
    subtype: int | None
    detail: str


@dataclass
class SemanticParseResult:
    entities: dict[int, EntityTimeline]
    objectives: list[ObjectiveRecord]
    spawn_kinds: dict[str, int]
    message_counts: dict[int, int]
    issues: list[SemanticIssue]
    issue_count: int
    unknown_transform_entities: set[int]
    parented_samples: int
    incomplete_samples: int
    first_time_ms: int | None = None
    last_time_ms: int | None = None
    min_time_ms: int | None = None
    max_time_ms: int | None = None
    shots: list[ShotRecord] = field(default_factory=list)
    damages: list[DamageRecord] = field(default_factory=list)
    skipped_messages: dict[str, int] = field(default_factory=dict)
    score_updates: list[tuple[int, str]] = field(default_factory=list)
    launches: list[MissileLaunch] = field(default_factory=list)

    def stream_summary(self) -> dict[str, object]:
        return {
            "record_count": sum(self.message_counts.values()),
            "first_time_ms": self.first_time_ms,
            "last_time_ms": self.last_time_ms,
            "min_time_ms": self.min_time_ms,
            "max_time_ms": self.max_time_ms,
            "message_counts": dict(sorted(self.message_counts.items())),
        }

    def summary(self) -> dict[str, object]:
        kind_counts: dict[str, int] = {}
        for entity in self.entities.values():
            kind_counts[entity.entity_kind] = kind_counts.get(entity.entity_kind, 0) + 1
        return {
            "entities": len(self.entities),
            "entity_kinds": dict(sorted(kind_counts.items())),
            "spawn_kinds": dict(sorted(self.spawn_kinds.items())),
            "position_samples": sum(len(entity.positions) for entity in self.entities.values()),
            "parented_samples": self.parented_samples,
            "incomplete_samples": self.incomplete_samples,
            "objective_events": len(self.objectives),
            "score_updates": len(self.score_updates),
            "shots": len(self.shots),
            "missile_launches": len(self.launches),
            "damage_events": len(self.damages),
            "health_samples": sum(len(entity.health) for entity in self.entities.values()),
            "stress_samples": sum(len(entity.stress) for entity in self.entities.values()),
            "supply_stock_samples": sum(len(entity.supply_stock) for entity in self.entities.values()),
            "unknown_transform_entities": len(self.unknown_transform_entities),
            "issues": self.issue_count,
            "message_counts": dict(sorted(self.message_counts.items())),
            "skipped_messages": dict(sorted(self.skipped_messages.items())),
        }


def decode_spawn(body: bytes, stream_time_ms: int) -> SpawnRecord:
    reader = WireReader(body)
    flags = reader.varint()
    try:
        kind = reader.blob().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SemanticFormatError("Spawn entity class is not UTF-8") from exc
    if kind not in {"Unit", "Missile", "Supply", "GhostRoot"}:
        raise UnsupportedSpawnKind(kind)
    if flags & 2:
        reader.varint()  # prefab ID
    net_id = reader.signed()
    owner = reader.signed()
    descriptor = reader.blob()
    position = (reader.f32(), reader.f32(), reader.f32())
    fields = WireFields.parse(descriptor) if kind in {"Unit", "Supply", "GhostRoot"} else None
    unit_type = fields.int(1) if fields is not None and kind in {"Unit", "GhostRoot"} else None
    option_ids = tuple(value for field, value in fields.values if field == 2 and isinstance(value, int)) if fields is not None else ()

    def float_field(number: int) -> float | None:
        if fields is None:
            return None
        raw = fields.bytes(number)
        return fields.f32(number) if raw is not None and len(raw) == 4 else None

    return SpawnRecord(
        stream_time_ms=stream_time_ms,
        entity_kind=kind,
        net_id=net_id,
        owner_player_id=owner,
        unit_type_id=unit_type,
        position=position,
        option_ids=option_ids,
        initial_health=float_field(6) if kind == "Unit" else None,
        initial_stress=float_field(16) if kind == "Unit" else None,
        initial_supply=float_field(1) if kind == "Supply" else None,
        missile_descriptor=descriptor if kind == "Missile" else None,
    )


def decode_launch(spawn: SpawnRecord) -> MissileLaunch | None:
    """Decode the WeaponShot envelope carried by Missile spawns, separate from RPCs."""
    if spawn.missile_descriptor is None:
        return None
    envelope = WireFields.parse(spawn.missile_descriptor)
    if envelope.int(1) != 101:
        return None
    nested = WireFields.parse(envelope.need_bytes(3))
    shot = WireFields.parse(nested.need_bytes(1))
    return MissileLaunch(spawn.stream_time_ms, spawn.net_id, envelope.need_int(4),
                         spawn.owner_player_id, shot.need_int(3))


def decode_shot(body: bytes, stream_time_ms: int) -> ShotRecord | None:
    reader = WireReader(body)
    shooter = reader.signed()
    reader.varint()  # component address
    size = reader.varint()
    if size < 1 or size - 1 != reader.remaining:
        raise SemanticFormatError(f"Weapon RPC size mismatch: declared {size}, remaining {reader.remaining}")
    envelope = WireFields.parse(reader.take(size - 1))
    if envelope.int(1) != 101:  # WeaponShot
        return None
    nested = WireFields.parse(envelope.need_bytes(3))
    shot = WireFields.parse(nested.need_bytes(1))
    point_raw = shot.bytes(5)
    point = None
    if point_raw:
        vector = WireFields.parse(point_raw)
        point = (vector.f32(1), vector.f32(2), vector.f32(3))
    return ShotRecord(stream_time_ms, shooter, shot.need_int(3), shot.int(6), point)


def decode_values(body: bytes) -> list[ValueUpdate]:
    """Decode GalaxyVarsFrame v1 HP/stress/supply floating-point updates."""
    reader = WireReader(body)
    if reader.byte() != 1:
        return []
    flags = reader.byte()
    if flags & 4 == 0 or flags & ~0x0F:
        return []
    if flags & 1:
        reader.blob()
    if flags & 2:
        for _ in range(reader.varint()):
            reader.signed()
            reader.blob()
    updates: list[ValueUpdate] = []
    for _ in range(reader.varint()):
        net_id = reader.signed()
        raw = reader.blob()
        if not raw.startswith(b"\xA2"):
            continue
        values = WireReader(raw[1:])
        parsed: list[tuple[int, float]] = []
        while values.remaining:
            key = values.byte()
            raw_value = values.blob()
            if len(raw_value) == 4:
                parsed.append((key, struct.unpack("<f", raw_value)[0]))
        updates.append(ValueUpdate(net_id, tuple(parsed)))
    return updates


def decode_transforms(body: bytes) -> list[TransformUpdate]:
    reader = WireReader(body)
    reader.varint()  # frame number
    reader.varint()  # server clock
    count = reader.varint()
    updates: list[TransformUpdate] = []
    for _ in range(count):
        net_id = reader.signed()
        mask = reader.byte()
        parent: int | None = None
        if mask == 0:
            transform_kind = reader.byte()
            if transform_kind in (1, 2):
                mask = 0xFF
                raw_parent = reader.signed()
                parent = raw_parent if raw_parent != 0 else None  # entity 0 is the world root
            elif transform_kind != 0:
                raise SemanticFormatError(f"Unknown transform kind {transform_kind} for entity {net_id}")
        components: list[float | None] = []
        for component in range(10):
            if mask & (1 << min(component, 7)):
                components.append(reader.f32())
            else:
                components.append(None)
        updates.append(TransformUpdate(net_id, tuple(components), parent))
    if reader.remaining:
        raise SemanticFormatError(f"Transform batch has {reader.remaining} trailing bytes")
    return updates


def decode_removal(body: bytes, stream_time_ms: int) -> RemovalRecord:
    fields = WireFields.parse(body)
    return RemovalRecord(stream_time_ms, fields.need_int(1), fields.bytes(2))


def decode_objective(body: bytes, stream_time_ms: int) -> ObjectiveRecord | None:
    return _objective(WireFields.parse(body), stream_time_ms)


def _objective(message: WireFields, stream_time_ms: int) -> ObjectiveRecord | None:
    if message.int(1) != 3:
        return None
    update = WireFields.parse(message.need_bytes(2))
    zone = WireFields.parse(update.need_bytes(1))
    side = zone.int(2)
    owner_team = {1: 0, 4: 1}.get(side)
    return ObjectiveRecord(
        stream_time_ms=stream_time_ms,
        zone_id=zone.need_int(1),
        owner_team=owner_team,
        player_id=update.need_int(3),
        taken=bool(update.int(2, 0)),
    )


def _append_status(samples: list[StatusSample], stream_time_ms: int, value: float) -> None:
    if math.isfinite(value) and (not samples or samples[-1].value != value):
        samples.append(StatusSample(stream_time_ms, value))


def parse_semantic_records(
    records: Iterable[StreamRecord],
    *,
    match: MatchRecord | None = None,
    strict: bool = False,
    max_issues: int = 50,
) -> SemanticParseResult:
    """Build timelines in one pass; malformed known payloads are explicit issues."""
    units = {unit.net_id: unit for unit in match.units} if match is not None else {}
    result = SemanticParseResult({}, [], {}, {}, [], 0, set(), 0, 0)

    def handle_error(record: StreamRecord, exc: Exception) -> None:
        result.issue_count += 1
        if len(result.issues) < max_issues:
            result.issues.append(SemanticIssue(record.stream_time_ms, record.message_type, record.subtype, str(exc)))
        if strict:
            raise SemanticFormatError(f"Invalid semantic record at {record.stream_time_ms}ms: {exc}") from exc

    for record in records:
        timestamp = record.stream_time_ms
        if result.first_time_ms is None:
            result.first_time_ms = result.min_time_ms = result.max_time_ms = timestamp
        result.last_time_ms = timestamp
        result.min_time_ms = min(result.min_time_ms, timestamp)
        result.max_time_ms = max(result.max_time_ms, timestamp)
        result.message_counts[record.message_type] = result.message_counts.get(record.message_type, 0) + 1
        try:
            if record.message_type == 0xD2 and record.subtype == 0x00:
                spawn = decode_spawn(record.body, record.stream_time_ms)
                result.spawn_kinds[spawn.entity_kind] = result.spawn_kinds.get(spawn.entity_kind, 0) + 1
                unit_type = spawn.unit_type_id
                model_unit = units.get(spawn.net_id)
                if spawn.entity_kind == "Unit" and model_unit is not None:
                    if model_unit.unit_type_id != spawn.unit_type_id:
                        raise SemanticFormatError(
                            f"Unit {spawn.net_id} model ID mismatch: stream={spawn.unit_type_id}, JSON={model_unit.unit_type_id}"
                        )
                    unit_type = model_unit.unit_type_id
                entity = EntityTimeline(
                    net_id=spawn.net_id,
                    entity_kind=spawn.entity_kind,
                    owner_player_id=spawn.owner_player_id,
                    unit_type_id=unit_type,
                    option_ids=spawn.option_ids,
                    born_stream_ms=spawn.stream_time_ms,
                )
                entity.positions.append(PositionSample(record.stream_time_ms, *spawn.position))
                if spawn.initial_health is not None:
                    _append_status(entity.health, record.stream_time_ms, spawn.initial_health)
                if spawn.initial_stress is not None:
                    _append_status(entity.stress, record.stream_time_ms, spawn.initial_stress)
                if spawn.initial_supply is not None:
                    _append_status(entity.supply_stock, record.stream_time_ms, spawn.initial_supply)
                if spawn.net_id in result.entities:
                    result.issue_count += 1
                    if len(result.issues) < max_issues:
                        result.issues.append(SemanticIssue(record.stream_time_ms, record.message_type, record.subtype, f"Entity {spawn.net_id} spawned more than once; last spawn replaced the timeline"))
                result.entities[spawn.net_id] = entity
                if spawn.entity_kind == "Missile":
                    try:
                        launch = decode_launch(spawn)
                    except WireFormatError as exc:
                        raise SemanticFormatError(f"Missile descriptor at record offset {record.offset}: {exc}") from exc
                    if launch is None:
                        key = "unsupported_missile_descriptor"
                        result.skipped_messages[key] = result.skipped_messages.get(key, 0) + 1
                    else:
                        result.launches.append(launch)

            elif record.message_type == 0xD6:
                for update in decode_transforms(record.body):
                    entity = result.entities.get(update.net_id)
                    if entity is None:
                        result.unknown_transform_entities.add(update.net_id)
                        continue
                    previous = entity.positions[-1] if entity.positions else None
                    if previous is not None and previous.parent_net_id != update.parent_net_id:
                        previous = None  # never forward-fill across coordinate spaces
                    old = previous or PositionSample(record.stream_time_ms, None, None, None)
                    old_coordinates = (old.x, old.y, old.z)
                    coordinates = [
                        update.components[index] if update.components[index] is not None else old_coordinates[index]
                        for index in range(3)
                    ]
                    if all(value is None for value in coordinates) and update.parent_net_id is None:
                        continue
                    sample = PositionSample(record.stream_time_ms, *coordinates, update.parent_net_id)
                    if entity.positions and entity.positions[-1].stream_time_ms == record.stream_time_ms:
                        entity.positions[-1] = sample
                    else:
                        entity.positions.append(sample)
                    result.parented_samples += int(sample.is_local)
                    result.incomplete_samples += int(sample.x is None or sample.y is None or sample.z is None)

            elif record.message_type == 0xDD and record.subtype == 0x00:
                updates = decode_values(record.body)
                if not updates and len(record.body) >= 2:
                    flags = record.body[1]
                    reason = None
                    if record.body[0] != 1:
                        reason = "galaxy_version"
                    elif flags & 4 == 0 or flags & ~0x0F:
                        reason = "galaxy_flags"
                    if reason is not None:
                        result.skipped_messages[reason] = result.skipped_messages.get(reason, 0) + 1
                for update in updates:
                    entity = result.entities.get(update.net_id)
                    if entity is None:
                        continue
                    for key, value in update.values:
                        if entity.entity_kind == "Unit" and key == 1:
                            if entity.health and value < entity.health[-1].value - 1e-6:
                                previous = entity.health[-1].value
                                result.damages.append(DamageRecord(record.stream_time_ms, entity.net_id, previous - value, previous, value))
                            _append_status(entity.health, record.stream_time_ms, value)
                        elif entity.entity_kind == "Unit" and key == 5:
                            _append_status(entity.stress, record.stream_time_ms, value)
                        elif entity.entity_kind == "Supply" and key == 3:
                            _append_status(entity.supply_stock, record.stream_time_ms, value)

            elif record.message_type == 0x02 and record.subtype == 0x64:
                shot = decode_shot(record.body, record.stream_time_ms)
                if shot is not None:
                    result.shots.append(shot)
                else:
                    result.skipped_messages["non_weapon_shot_rpc"] = result.skipped_messages.get("non_weapon_shot_rpc", 0) + 1

            elif record.message_type == 0xD4 and record.subtype == 0x00:
                removal = decode_removal(record.body, record.stream_time_ms)
                entity = result.entities.get(removal.net_id)
                if entity is not None:
                    entity.end_stream_ms = removal.stream_time_ms
                    entity.removal_reason = removal.reason

            elif record.message_type == 0x00 and record.subtype == 0x51:
                message = WireFields.parse(record.body)
                if message.int(1) == 0x0D:
                    payload = message.need_bytes(2)
                    if len(payload) != 16:
                        raise SemanticFormatError(
                            f"Score payload at record offset {record.offset}: expected 16 bytes, got {len(payload)}"
                        )
                    # Keep the raw evidence. No assumption about team ordering or score encoding.
                    result.score_updates.append((timestamp, payload.hex()))
                objective = _objective(message, timestamp)
                if objective is not None:
                    result.objectives.append(objective)
        except UnsupportedSpawnKind as exc:
            # PlayerCamera and other out-of-scope classes have different payloads.
            result.spawn_kinds[exc.entity_kind] = result.spawn_kinds.get(exc.entity_kind, 0) + 1
        except (WireFormatError, SemanticFormatError, UnicodeError) as exc:
            handle_error(record, exc)
    return result


def compact_positions(positions: list[PositionSample]) -> list[PositionSample]:
    """Drop stationary heartbeat samples while preserving both segment endpoints."""
    compact: list[PositionSample] = []
    for index, sample in enumerate(positions):
        if compact and index + 1 < len(positions):
            previous = compact[-1]
            following = positions[index + 1]
            current_value = (sample.x, sample.y, sample.z, sample.parent_net_id)
            if current_value == (previous.x, previous.y, previous.z, previous.parent_net_id) and current_value == (following.x, following.y, following.z, following.parent_net_id):
                continue
        compact.append(sample)
    return compact


def parse_semantic_stream(
    data: bytes,
    *,
    match: MatchRecord | None = None,
    strict: bool = False,
) -> SemanticParseResult:
    return parse_semantic_records(iter_session_records(data), match=match, strict=strict)
