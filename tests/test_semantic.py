from __future__ import annotations

import struct
import unittest
from pathlib import Path

from ba_analyzer.parser.archive import load_replay
from ba_analyzer.parser.model_parser import parse_match
from ba_analyzer.parser.semantic import (
    SemanticFormatError,
    StreamRecord,
    UnsupportedSpawnKind,
    decode_objective,
    decode_removal,
    decode_shot,
    decode_spawn,
    decode_transforms,
    decode_values,
    parse_semantic_records,
    parse_semantic_stream,
)
from ba_analyzer.parser.wire import WireFormatError


SAMPLE = Path("samples/fight_10348003.replay.zip")


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def signed(value: int) -> bytes:
    return varint((value << 1) ^ (value >> 63))


def vint_field(number: int, value: int) -> bytes:
    return varint(number << 3) + varint(value)


def bytes_field(number: int, value: bytes) -> bytes:
    return varint((number << 3) | 2) + varint(len(value)) + value


def record(time_ms: int, kind: int, subtype: int | None, body: bytes) -> StreamRecord:
    return StreamRecord(0, time_ms, kind, subtype, body, b"")


def spawn_body(kind: str = "Unit", net_id: int = 100, owner: int = 7) -> bytes:
    descriptor = vint_field(1, 501)
    return (
        varint(0) + varint(len(kind)) + kind.encode()
        + signed(net_id) + signed(owner) + varint(len(descriptor)) + descriptor
        + struct.pack("<fff", 100.0, 20.0, -300.0)
    )


class SemanticDecodeTests(unittest.TestCase):
    def test_unit_spawn(self) -> None:
        spawn = decode_spawn(spawn_body(), 1234)
        self.assertEqual(spawn.net_id, 100)
        self.assertEqual(spawn.owner_player_id, 7)
        self.assertEqual(spawn.unit_type_id, 501)
        self.assertEqual(spawn.position, (100.0, 20.0, -300.0))

    def test_out_of_scope_spawn_is_explicitly_skipped(self) -> None:
        with self.assertRaises(UnsupportedSpawnKind) as caught:
            decode_spawn(spawn_body("PlayerCamera"), 0)
        self.assertEqual(caught.exception.entity_kind, "PlayerCamera")

    def test_transform_batch_and_world_root(self) -> None:
        body = bytearray(varint(1) + varint(2) + varint(3))
        body += signed(10) + bytes([0b111]) + struct.pack("<fff", 1.0, 2.0, 3.0)
        body += signed(11) + b"\x00\x01" + signed(0) + struct.pack("<10f", *range(10))
        body += signed(12) + b"\x00\x00"
        updates = decode_transforms(bytes(body))
        self.assertEqual(len(updates), 3)
        self.assertEqual(updates[0].components[:3], (1.0, 2.0, 3.0))
        self.assertIsNone(updates[1].parent_net_id)
        self.assertEqual(updates[1].components, tuple(float(x) for x in range(10)))
        self.assertTrue(all(value is None for value in updates[2].components))

    def test_nonzero_parent_is_preserved_as_local_space(self) -> None:
        body = varint(0) + varint(0) + varint(1) + signed(10) + b"\x00\x02" + signed(99) + struct.pack("<10f", *range(10))
        (update,) = decode_transforms(body)
        self.assertEqual(update.parent_net_id, 99)

    def test_weapon_shot(self) -> None:
        vector = bytes_field(1, struct.pack("<f", 10.0)) + bytes_field(2, struct.pack("<f", 2.0)) + bytes_field(3, struct.pack("<f", -20.0))
        shot = vint_field(3, 90) + vint_field(6, 200) + bytes_field(5, vector)
        nested = bytes_field(1, shot)
        envelope = vint_field(1, 101) + bytes_field(3, nested)
        body = signed(100) + varint(7) + varint(len(envelope) + 1) + envelope
        result = decode_shot(body, 9000)
        self.assertIsNotNone(result)
        self.assertEqual(result.shooter_net_id, 100)
        self.assertEqual(result.ammo_id, 90)
        self.assertEqual(result.target_net_id, 200)
        self.assertEqual(result.target_point, (10.0, 2.0, -20.0))

    def test_galaxy_values(self) -> None:
        values = (
            b"\xA2\x01\x04" + struct.pack("<f", 14.0)
            + b"\x05\x04" + struct.pack("<f", 2.0)
            + b"\x03\x04" + struct.pack("<f", 500.0)
        )
        body = b"\x01\x04" + varint(1) + signed(100) + varint(len(values)) + values
        (update,) = decode_values(body)
        self.assertEqual(update.net_id, 100)
        self.assertEqual(update.values, ((1, 14.0), (5, 2.0), (3, 500.0)))

    def test_transform_trailing_bytes_are_rejected(self) -> None:
        with self.assertRaises(SemanticFormatError):
            decode_transforms(varint(0) + varint(0) + varint(0) + b"extra")

    def test_removal_and_objective(self) -> None:
        removal = decode_removal(vint_field(1, 100) + bytes_field(2, b"\x14\x00\x00\x00\x00"), 500)
        self.assertEqual(removal.net_id, 100)
        self.assertEqual(removal.reason, b"\x14\x00\x00\x00\x00")

        zone = vint_field(1, 103) + vint_field(2, 1)
        update = bytes_field(1, zone) + vint_field(2, 1) + vint_field(3, 620331)
        message = vint_field(1, 3) + bytes_field(2, update)
        objective = decode_objective(message, 145599)
        self.assertIsNotNone(objective)
        self.assertEqual(objective.zone_id, 103)
        self.assertEqual(objective.owner_team, 0)
        self.assertEqual(objective.player_id, 620331)

    def test_timeline_forward_fill_and_removal(self) -> None:
        transform = varint(0) + varint(0) + varint(1) + signed(100) + b"\x01" + struct.pack("<f", 125.0)
        records = [
            record(60000, 0xD2, 0, spawn_body()),
            record(60100, 0xD6, None, transform),
            record(60200, 0xD4, 0, vint_field(1, 100)),
        ]
        result = parse_semantic_records(records, strict=True)
        entity = result.entities[100]
        self.assertEqual(len(entity.positions), 2)
        self.assertEqual(entity.positions[-1].map_xz, (125.0, 300.0))
        self.assertEqual(entity.end_stream_ms, 60200)
        self.assertEqual(result.issue_count, 0)

    def test_malformed_known_payload_can_be_collected(self) -> None:
        result = parse_semantic_records([record(1, 0xD4, 0, b"")])
        self.assertEqual(result.issue_count, 1)
        with self.assertRaises(SemanticFormatError):
            parse_semantic_records([record(1, 0xD4, 0, b"")], strict=True)


@unittest.skipUnless(SAMPLE.is_file(), "real replay sample is not available")
class RealSemanticTests(unittest.TestCase):
    def test_real_semantic_baseline(self) -> None:
        bundle = load_replay(SAMPLE)
        match = parse_match(bundle)
        result = parse_semantic_stream(bundle.read_stream(), match=match)
        self.assertEqual(result.issue_count, 0)
        self.assertEqual(result.spawn_kinds["Unit"], 582)
        self.assertEqual(result.spawn_kinds["PlayerCamera"], 11)
        self.assertEqual(sum(1 for e in result.entities.values() if e.entity_kind == "Unit"), 582)
        self.assertEqual({e.net_id for e in result.entities.values() if e.entity_kind == "Unit"}, {u.net_id for u in match.units})
        self.assertEqual(result.parented_samples, 0)
        self.assertEqual(result.incomplete_samples, 0)
        self.assertEqual(len(result.objectives), 34)
        self.assertEqual(len(result.shots), 8380)
        self.assertEqual(len(result.damages), 6139)
        self.assertAlmostEqual(sum(damage.amount for damage in result.damages), 7908.484946975717, places=4)
        self.assertEqual(result.damages[0].victim_net_id, 276424)
        self.assertEqual(result.objectives[0].zone_id, 103)
        self.assertEqual(result.objectives[0].stream_time_ms, 145599)


if __name__ == "__main__":
    unittest.main()
