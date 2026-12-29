"""Focused tests for the low-level session stream parser."""

from __future__ import annotations

import unittest
import zipfile
from pathlib import Path

from ba_analyzer.parser.stream_parser import (
    StreamFormatError,
    StreamRecord,
    iter_session_records,
    parse_session_message,
    summarize_session,
)


def enc_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("varint value must be non-negative")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def enc_tag(field_number: int, wire_type: int) -> bytes:
    return enc_varint((field_number << 3) | wire_type)


def enc_varint_field(field_number: int, value: int) -> bytes:
    return enc_tag(field_number, 0) + enc_varint(value)


def enc_len_field(field_number: int, payload: bytes) -> bytes:
    return enc_tag(field_number, 2) + enc_varint(len(payload)) + payload


def enc_fixed_field(field_number: int, wire_type: int, payload: bytes) -> bytes:
    expected = 8 if wire_type == 1 else 4 if wire_type == 5 else None
    if expected is None or len(payload) != expected:
        raise ValueError("invalid fixed field fixture")
    return enc_tag(field_number, wire_type) + payload


def make_message(
    message_type: int,
    subtype: int | None,
    body: bytes,
) -> bytes:
    if message_type == 0xD6:
        if subtype is not None:
            raise ValueError("0xD6 messages do not have a subtype")
        return bytes((message_type,)) + len(body).to_bytes(2, "little") + body

    if subtype is None:
        raise ValueError("normal messages require a subtype")
    return (
        bytes((message_type, subtype))
        + len(body).to_bytes(2, "little")
        + body
    )


def make_record_payload(
    *,
    time_ms: int | None = None,
    message: bytes | None = None,
    extra_before: bytes = b"",
    extra_after: bytes = b"",
) -> bytes:
    payload = bytearray(extra_before)
    if time_ms is not None:
        payload += enc_varint_field(2, time_ms)
    if message is not None:
        payload += enc_len_field(3, message)
    payload += extra_after
    return bytes(payload)


def make_record(
    *,
    time_ms: int | None = None,
    message: bytes | None = None,
    extra_before: bytes = b"",
    extra_after: bytes = b"",
) -> bytes:
    return enc_len_field(
        1,
        make_record_payload(
            time_ms=time_ms,
            message=message,
            extra_before=extra_before,
            extra_after=extra_after,
        ),
    )


class ParseSessionMessageTests(unittest.TestCase):
    def test_normal_message(self) -> None:
        message = make_message(0x02, 0x64, b"payload")
        self.assertEqual(parse_session_message(message), (0x02, 0x64, b"payload"))

    def test_normal_message_uses_little_endian_length(self) -> None:
        body = bytes(range(256)) + b"xy"  # 258 bytes -> 0x0102 LE
        message = make_message(0x02, 0x18, body)
        self.assertEqual(message[2:4], b"\x02\x01")
        self.assertEqual(parse_session_message(message), (0x02, 0x18, body))

    def test_special_d6_message_has_no_subtype(self) -> None:
        body = b"x" * 300  # 0x012c LE
        message = make_message(0xD6, None, body)
        self.assertEqual(message[:3], b"\xd6\x2c\x01")
        self.assertEqual(parse_session_message(message), (0xD6, None, body))

    def test_zero_length_body_is_allowed_for_valid_header(self) -> None:
        self.assertEqual(parse_session_message(b"\x02\x03\x00\x00"), (0x02, 0x03, b""))
        self.assertEqual(parse_session_message(b"\xd6\x00\x00"), (0xD6, None, b""))

    def test_empty_and_truncated_headers_are_rejected(self) -> None:
        with self.assertRaises(StreamFormatError) as cm:
            parse_session_message(b"", offset=12)
        self.assertEqual(cm.exception.offset, 12)
        self.assertIn("12", str(cm.exception))

        for message in (b"\x02", b"\x02\x03", b"\x02\x03\x00", b"\xd6", b"\xd6\x00"):
            with self.subTest(message=message):
                with self.assertRaises(StreamFormatError):
                    parse_session_message(message)

    def test_declared_body_length_mismatch_is_rejected(self) -> None:
        too_long = b"\x02\x03\x05\x00abc"  # declares 5 bytes, only 3 present
        too_short = b"\x02\x03\x02\x00abc"  # declares 2 bytes, 3 present
        with self.assertRaises(StreamFormatError) as cm:
            parse_session_message(too_long, offset=40)
        self.assertEqual(cm.exception.offset, 40)
        with self.assertRaises(StreamFormatError):
            parse_session_message(too_short)
        with self.assertRaises(StreamFormatError):
            parse_session_message(b"\xd6\x04\x00abc")

    def test_invalid_offset_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_session_message(b"\x02\x03\x00\x00", offset=-1)

    def test_memoryview_and_bytearray_inputs(self) -> None:
        message = make_message(0x02, 0x03, b"z")
        self.assertEqual(
            parse_session_message(bytearray(message)),
            (0x02, 0x03, b"z"),
        )
        self.assertEqual(
            parse_session_message(memoryview(message)),
            (0x02, 0x03, b"z"),
        )


class IterSessionRecordsTests(unittest.TestCase):
    def test_normal_records_and_metadata(self) -> None:
        message_a = make_message(0x02, 0x64, b"alpha")
        message_b = make_message(0xD6, None, b"beta" * 100)
        record_a = make_record(time_ms=30, message=message_a)
        record_b = make_record(time_ms=1880932, message=message_b)
        stream = record_a + record_b

        records = list(iter_session_records(stream))
        self.assertEqual(len(records), 2)

        first, second = records
        self.assertIsInstance(first, StreamRecord)
        self.assertEqual(first.offset, 0)
        self.assertEqual(first.stream_time_ms, 30)
        self.assertEqual(first.time_s, 0.03)
        self.assertEqual(first.message_type, 0x02)
        self.assertEqual(first.subtype, 0x64)
        self.assertEqual(first.body, b"alpha")
        self.assertEqual(first.raw_message, message_a)

        self.assertEqual(second.offset, len(record_a))
        self.assertEqual(second.stream_time_ms, 1880932)
        self.assertAlmostEqual(second.time_s, 1880.932)
        self.assertEqual(second.message_type, 0xD6)
        self.assertIsNone(second.subtype)
        self.assertEqual(second.body, b"beta" * 100)
        self.assertEqual(second.raw_message, message_b)

        with self.assertRaises(Exception):
            first.stream_time_ms = 1  # type: ignore[misc]

    def test_missing_time_field_defaults_to_zero(self) -> None:
        stream = make_record(time_ms=None, message=make_message(0x02, 0x03, b"a"))
        (record,) = list(iter_session_records(stream))
        self.assertEqual(record.stream_time_ms, 0)
        self.assertEqual(record.time_s, 0.0)

    def test_record_field_order_is_not_required(self) -> None:
        message = make_message(0x02, 0x03, b"ordered")
        payload = enc_len_field(3, message) + enc_varint_field(2, 123)
        stream = enc_len_field(1, payload)
        (record,) = list(iter_session_records(stream))
        self.assertEqual(record.stream_time_ms, 123)
        self.assertEqual(record.raw_message, message)

    def test_duplicate_time_and_message_fields_use_last_one_wins(self) -> None:
        first = make_message(0x02, 0x03, b"first")
        last = make_message(0x02, 0x64, b"last")
        payload = (
            enc_varint_field(2, 10)
            + enc_len_field(3, first)
            + enc_varint_field(2, 20)
            + enc_len_field(3, last)
        )
        (record,) = list(iter_session_records(enc_len_field(1, payload)))
        self.assertEqual(record.stream_time_ms, 20)
        self.assertEqual(record.subtype, 0x64)
        self.assertEqual(record.body, b"last")

    def test_unknown_outer_and_record_fields_are_skipped(self) -> None:
        outer_unknown = b"".join(
            (
                enc_varint_field(2, 300),
                enc_fixed_field(3, 1, b"12345678"),
                enc_len_field(4, b"outer-delimited"),
                enc_fixed_field(5, 5, b"abcd"),
            )
        )
        record_unknown = b"".join(
            (
                enc_varint_field(8, 999),
                enc_fixed_field(9, 1, b"ABCDEFGH"),
                enc_len_field(10, b"inner-delimited"),
                enc_fixed_field(11, 5, b"wxyz"),
            )
        )
        message = make_message(0x02, 0x03, b"body")
        stream = (
            outer_unknown
            + make_record(
                time_ms=7,
                message=message,
                extra_before=record_unknown,
                extra_after=record_unknown,
            )
            + outer_unknown
        )
        (record,) = list(iter_session_records(stream))
        self.assertEqual(record.offset, len(outer_unknown))
        self.assertEqual(record.stream_time_ms, 7)
        self.assertEqual(record.message_type, 0x02)
        self.assertEqual(record.subtype, 0x03)
        self.assertEqual(record.body, b"body")

    def test_outer_field1_with_wrong_wire_type_is_rejected(self) -> None:
        for wire in (0, 1, 5):
            with self.subTest(wire=wire):
                data = enc_tag(1, wire) + (b"\x00" * 8 if wire == 1 else b"\x00" * 4)
                with self.assertRaises(StreamFormatError) as cm:
                    list(iter_session_records(data))
                self.assertEqual(cm.exception.offset, 0)

    def test_record_known_fields_with_wrong_wire_type_are_rejected(self) -> None:
        wrong_time_wire = enc_len_field(2, b"not-a-varint")
        stream = enc_len_field(1, wrong_time_wire)
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(stream))

        wrong_message_wire = enc_varint_field(3, 1)
        stream = enc_len_field(1, wrong_message_wire)
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(stream))

    def test_invalid_wire_types_are_rejected_outer_and_inner(self) -> None:
        for wire in (3, 4, 6, 7):
            with self.subTest(scope="outer", wire=wire):
                with self.assertRaises(StreamFormatError) as cm:
                    list(iter_session_records(enc_tag(1, wire)))
                self.assertEqual(cm.exception.offset, 0)

            with self.subTest(scope="record", wire=wire):
                payload = enc_tag(4, wire)
                with self.assertRaises(StreamFormatError):
                    list(iter_session_records(enc_len_field(1, payload)))

    def test_field_number_zero_is_rejected(self) -> None:
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(enc_tag(0, 0) + b"\x00"))
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(enc_len_field(1, enc_tag(0, 0) + b"\x00")))

    def test_truncated_outer_tag_varint(self) -> None:
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(b"\x80"))
        self.assertEqual(cm.exception.offset, 0)
        self.assertIn("truncated varint", str(cm.exception))

    def test_truncated_outer_length_varint(self) -> None:
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(b"\x0a\x80"))
        self.assertEqual(cm.exception.offset, 1)
        self.assertIn("truncated varint", str(cm.exception))

    def test_truncated_inner_field_varint(self) -> None:
        # Outer record with two bytes of payload: field 2 tag + dangling varint.
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(b"\x0a\x02\x10\x80"))
        self.assertEqual(cm.exception.offset, 3)

    def test_varint_longer_than_ten_bytes_is_rejected(self) -> None:
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(b"\x80" * 10 + b"\x00"))
        self.assertEqual(cm.exception.offset, 0)
        self.assertIn("exceeds 10 bytes", str(cm.exception))

    def test_varint_overflow_uint64_is_rejected(self) -> None:
        # 10th byte contributes bits above bit 63.
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(b"\x0a" + b"\xff" * 9 + b"\x02"))
        self.assertEqual(cm.exception.offset, 1)
        self.assertIn("overflows uint64", str(cm.exception))

    def test_max_uint64_varint_decodes_then_fails_boundary(self) -> None:
        data = b"\x0a" + enc_varint((1 << 64) - 1)
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(data))
        self.assertEqual(cm.exception.offset, 0)
        self.assertIn("remain", str(cm.exception))

    def test_truncated_outer_record_payload(self) -> None:
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(b"\x0a\x05\x10\x01"))
        self.assertEqual(cm.exception.offset, 0)

    def test_truncated_record_field3_length(self) -> None:
        # Keep outer length consistent, but inflate field 3 declared length.
        bad_payload = enc_varint_field(2, 1) + enc_tag(3, 2) + enc_varint(99) + b"ab"
        stream = enc_len_field(1, bad_payload)
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(stream))

    def test_truncated_inner_message_header_and_mismatch(self) -> None:
        # Field 3 contains a 2-byte message, too short for a normal header.
        stream = make_record(time_ms=1, message=b"\x02\x03")
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(stream))
        self.assertEqual(cm.exception.record_offset, 0)

        # Message declaration disagrees with the field 3 slice length.
        stream = make_record(
            time_ms=1,
            message=b"\x02\x03\x05\x00abc",  # declares 5 body bytes, has 3
        )
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(stream))

    def test_empty_message_field_and_missing_message_field(self) -> None:
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(make_record(time_ms=1, message=b"")))

        stream = enc_len_field(1, enc_varint_field(2, 1))
        with self.assertRaises(StreamFormatError) as cm:
            list(iter_session_records(stream))
        self.assertEqual(cm.exception.offset, 0)
        self.assertIn("missing field 3", str(cm.exception))

        empty_record = enc_len_field(1, b"")
        with self.assertRaises(StreamFormatError):
            list(iter_session_records(empty_record))

    def test_truncated_unknown_field_values(self) -> None:
        cases = {
            "fixed64": enc_tag(9, 1) + b"1234",
            "fixed32": enc_tag(9, 5) + b"12",
            "delimited": enc_tag(9, 2) + enc_varint(10) + b"abc",
            "varint": enc_tag(9, 0) + b"\x80",
        }
        for name, payload in cases.items():
            with self.subTest(name=name, scope="record"):
                with self.assertRaises(StreamFormatError):
                    list(iter_session_records(enc_len_field(1, payload)))
            with self.subTest(name=name, scope="outer"):
                with self.assertRaises(StreamFormatError):
                    list(iter_session_records(payload))

    def test_empty_stream_returns_empty_iterator(self) -> None:
        self.assertEqual(list(iter_session_records(b"")), [])
        self.assertEqual(list(iter_session_records(bytearray())), [])
        self.assertEqual(list(iter_session_records(memoryview(b""))), [])

    def test_iteration_is_lazy(self) -> None:
        first = make_record(
            time_ms=10, message=make_message(0x02, 0x03, b"first")
        )
        # The second record has a truncated length varint.
        data = first + b"\x0a\x80"
        iterator = iter_session_records(data)
        self.assertIs(iter(iterator), iterator)

        record = next(iterator)
        self.assertEqual(record.body, b"first")
        with self.assertRaises(StreamFormatError):
            next(iterator)

    def test_bytearray_and_memoryview_inputs(self) -> None:
        message = make_message(0xD6, None, b"data")
        stream = make_record(time_ms=42, message=message)
        expected = [(0, 42, 0xD6, None, b"data", message)]

        for source in (bytearray(stream), memoryview(stream)):
            with self.subTest(source_type=type(source).__name__):
                records = list(iter_session_records(source))
                self.assertEqual(
                    [
                        (
                            r.offset,
                            r.stream_time_ms,
                            r.message_type,
                            r.subtype,
                            r.body,
                            r.raw_message,
                        )
                        for r in records
                    ],
                    expected,
                )

    def test_invalid_input_type_is_rejected(self) -> None:
        with self.assertRaises(TypeError):
            list(iter_session_records("not-bytes"))  # type: ignore[arg-type]


class SummarizeSessionTests(unittest.TestCase):
    def test_summary_counts_and_time_range(self) -> None:
        message_a = make_message(0x02, 0x03, b"a")
        message_b = make_message(0xD6, None, b"b")
        stream = b"".join(
            (
                make_record(time_ms=100, message=message_a),
                make_record(time_ms=50, message=message_b),
                make_record(time_ms=250, message=message_a),
            )
        )
        summary = summarize_session(stream)
        self.assertEqual(summary["record_count"], 3)
        self.assertEqual(summary["first_time_ms"], 100)
        self.assertEqual(summary["last_time_ms"], 250)
        self.assertEqual(summary["min_time_ms"], 50)
        self.assertEqual(summary["max_time_ms"], 250)
        self.assertEqual(summary["message_counts"], {0x02: 2, 0xD6: 1})

    def test_empty_summary(self) -> None:
        summary = summarize_session(b"")
        self.assertEqual(summary["record_count"], 0)
        self.assertIsNone(summary["first_time_ms"])
        self.assertIsNone(summary["last_time_ms"])
        self.assertIsNone(summary["min_time_ms"])
        self.assertIsNone(summary["max_time_ms"])
        self.assertEqual(summary["message_counts"], {})


class RealSampleSmokeTests(unittest.TestCase):
    SAMPLE_PATH = (
        Path(__file__).resolve().parents[1]
        / "samples"
        / "fight_10348003.replay.zip"
    )

    def setUp(self) -> None:
        if not self.SAMPLE_PATH.is_file():
            self.skipTest(f"sample replay not available: {self.SAMPLE_PATH}")

    def test_real_session_bin_decodes_and_matches_summary(self) -> None:
        with zipfile.ZipFile(self.SAMPLE_PATH) as archive:
            data = archive.read("stream/session.bin")

        summary = summarize_session(data)

        # Baseline for the checked-in sample; exact counts guard regressions.
        self.assertEqual(summary["record_count"], 117053)
        self.assertEqual(summary["first_time_ms"], 0)
        self.assertEqual(summary["last_time_ms"], 1_880_932)
        self.assertEqual(summary["min_time_ms"], 0)
        self.assertEqual(summary["max_time_ms"], 1_880_932)
        self.assertEqual(
            summary["message_counts"],
            {
                0: 38086,
                2: 12473,
                205: 1,
                206: 2,
                208: 2,
                209: 10998,
                210: 1533,
                212: 1334,
                214: 18809,
                215: 49,
                221: 33766,
            },
        )

        count = 0
        counts: dict[int, int] = {}
        previous_offset = -1
        first_record: StreamRecord | None = None
        last_record: StreamRecord | None = None
        for record in iter_session_records(data):
            if first_record is None:
                first_record = record
            last_record = record
            self.assertGreater(record.offset, previous_offset)
            previous_offset = record.offset
            self.assertGreaterEqual(record.stream_time_ms, 0)
            self.assertGreater(len(record.body), 0)
            if record.message_type == 0xD6:
                self.assertIsNone(record.subtype)
            else:
                self.assertIsNotNone(record.subtype)
            self.assertEqual(
                len(record.raw_message),
                (3 if record.message_type == 0xD6 else 4) + len(record.body),
            )
            counts[record.message_type] = counts.get(record.message_type, 0) + 1
            count += 1

        self.assertEqual(count, summary["record_count"])
        self.assertEqual(counts, summary["message_counts"])
        self.assertIsNotNone(first_record)
        self.assertIsNotNone(last_record)
        assert first_record is not None and last_record is not None
        self.assertEqual(first_record.offset, 0)
        self.assertEqual(first_record.stream_time_ms, 0)
        self.assertEqual(first_record.message_type, 0x00)
        self.assertEqual(first_record.subtype, 0x98)
        self.assertEqual(first_record.body, b"\x0a")
        self.assertEqual(last_record.stream_time_ms, 1_880_932)
        self.assertLess(last_record.offset, len(data))


if __name__ == "__main__":
    unittest.main()
