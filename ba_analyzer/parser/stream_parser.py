"""Low-level decoder for Broken Arrow ``stream/session.bin`` data.

The stream is a sequence of protobuf-like outer fields (field 1, wire type 2).
Each record contains field 2 (``stream_time_ms``, varint) and field 3
(message bytes, length-delimited).  This module only decodes framing, the
message envelope, and the common 16-bit little-endian body length.  It does
not interpret message payloads or assign gameplay semantics.

All functions are intentionally strict about boundaries and malformed input so
that errors point at the exact byte offset where decoding failed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

__all__ = [
    "StreamFormatError",
    "StreamRecord",
    "iter_session_records",
    "parse_session_message",
    "summarize_session",
]

_MAX_VARINT_BYTES = 10
_UINT64_MAX = (1 << 64) - 1
_SPECIAL_TYPE_NO_SUBTYPE = 0xD6
_VALID_WIRE_TYPES = frozenset((0, 1, 2, 5))


class StreamFormatError(ValueError):
    """Raised when session stream framing or a message header is malformed."""

    def __init__(
        self,
        message: str,
        *,
        offset: int | None = None,
        record_offset: int | None = None,
    ) -> None:
        self.detail = message
        self.offset = offset
        self.record_offset = record_offset

        location = []
        if offset is not None:
            location.append(f"byte offset {offset}")
        if record_offset is not None and record_offset != offset:
            location.append(f"record offset {record_offset}")
        if location:
            text = f"session stream error at {', '.join(location)}: {message}"
        else:
            text = f"session stream error: {message}"
        super().__init__(text)


@dataclass(frozen=True)
class StreamRecord:
    """One decoded outer stream record."""

    offset: int
    stream_time_ms: int
    message_type: int
    subtype: int | None
    body: bytes
    raw_message: bytes

    @property
    def time_s(self) -> float:
        """Stream timestamp in seconds (no clock-zero calibration applied)."""

        return self.stream_time_ms / 1000.0


def _as_view(data: bytes | bytearray | memoryview) -> memoryview:
    if isinstance(data, memoryview):
        view = data
    elif isinstance(data, (bytes, bytearray)):
        view = memoryview(data)
    else:
        raise TypeError(
            "expected bytes, bytearray, or memoryview, "
            f"got {type(data).__name__}"
        )

    if view.ndim != 1 or view.itemsize != 1:
        try:
            view = view.cast("B")
        except TypeError as exc:
            raise TypeError("memoryview must be a contiguous byte buffer") from exc
    return view


def _read_varint(
    buf: memoryview,
    pos: int,
    end: int,
    *,
    base_offset: int,
    what: str,
    record_offset: int | None = None,
) -> tuple[int, int]:
    """Read an unsigned protobuf varint constrained to at most 64 bits."""

    start = pos
    absolute_start = base_offset + start
    value = 0
    shift = 0

    for index in range(_MAX_VARINT_BYTES):
        if pos >= end:
            raise StreamFormatError(
                f"truncated varint while reading {what} "
                f"(started at byte offset {absolute_start})",
                offset=absolute_start,
                record_offset=record_offset,
            )

        byte = buf[pos]
        pos += 1

        if index == _MAX_VARINT_BYTES - 1:
            if byte & 0x80:
                raise StreamFormatError(
                    f"varint while reading {what} exceeds 10 bytes "
                    f"(started at byte offset {absolute_start})",
                    offset=absolute_start,
                    record_offset=record_offset,
                )
            if byte > 0x01:
                raise StreamFormatError(
                    f"varint while reading {what} overflows uint64 "
                    f"(started at byte offset {absolute_start})",
                    offset=absolute_start,
                    record_offset=record_offset,
                )

        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            if value > _UINT64_MAX:  # defensive; the 10-byte check covers this
                raise StreamFormatError(
                    f"varint while reading {what} overflows uint64 "
                    f"(started at byte offset {absolute_start})",
                    offset=absolute_start,
                    record_offset=record_offset,
                )
            return value, pos

        shift += 7

    # The loop always returns or raises on the 10th byte.
    raise StreamFormatError(
        f"varint while reading {what} exceeds 10 bytes "
        f"(started at byte offset {absolute_start})",
        offset=absolute_start,
        record_offset=record_offset,
    )


def _skip_value(
    buf: memoryview,
    pos: int,
    end: int,
    wire_type: int,
    *,
    field_start: int,
    what: str,
    record_offset: int | None = None,
) -> int:
    """Skip one protobuf field value whose tag was already consumed."""

    if wire_type == 0:
        _, pos = _read_varint(
            buf,
            pos,
            end,
            base_offset=0,
            what=f"{what} value",
            record_offset=record_offset,
        )
        return pos

    if wire_type == 1:
        if end - pos < 8:
            raise StreamFormatError(
                f"truncated fixed64 value for {what} at byte offset {field_start}",
                offset=field_start,
                record_offset=record_offset,
            )
        return pos + 8

    if wire_type == 2:
        length, pos = _read_varint(
            buf,
            pos,
            end,
            base_offset=0,
            what=f"{what} length",
            record_offset=record_offset,
        )
        if length > end - pos:
            raise StreamFormatError(
                f"length-delimited {what} declares {length} bytes, "
                f"only {end - pos} bytes remain",
                offset=field_start,
                record_offset=record_offset,
            )
        return pos + length

    if wire_type == 5:
        if end - pos < 4:
            raise StreamFormatError(
                f"truncated fixed32 value for {what} at byte offset {field_start}",
                offset=field_start,
                record_offset=record_offset,
            )
        return pos + 4

    raise StreamFormatError(
        f"invalid protobuf wire type {wire_type} for {what} at byte offset {field_start}",
        offset=field_start,
        record_offset=record_offset,
    )


def parse_session_message(
    message: bytes | bytearray | memoryview,
    *,
    offset: int = 0,
) -> tuple[int, int | None, bytes]:
    """Decode one inner session message envelope.

    Normal messages are ``[type:u8][subtype:u8][body_len:u16 LE][body]``.
    Message type ``0xD6`` omits the subtype byte and is encoded as
    ``[type:u8][body_len:u16 LE][body]``.

    Returns ``(message_type, subtype_or_none, body)``.  ``offset`` is the
    absolute byte offset of ``message`` in the stream and is used in errors.
    """

    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("offset must be a non-negative integer")

    view = _as_view(message)
    size = len(view)
    if size == 0:
        raise StreamFormatError("empty session message", offset=offset)

    message_type = view[0]
    if message_type == _SPECIAL_TYPE_NO_SUBTYPE:
        header_size = 3
        if size < header_size:
            raise StreamFormatError(
                f"truncated message header for type 0x{message_type:02X}: "
                f"expected {header_size} bytes, got {size}",
                offset=offset,
            )
        body_length = view[1] | (view[2] << 8)
        subtype: int | None = None
    else:
        header_size = 4
        if size < header_size:
            raise StreamFormatError(
                f"truncated message header for type 0x{message_type:02X}: "
                f"expected at least {header_size} bytes, got {size}",
                offset=offset,
            )
        subtype = view[1]
        body_length = view[2] | (view[3] << 8)

    actual_body_length = size - header_size
    if body_length != actual_body_length:
        raise StreamFormatError(
            f"message type 0x{message_type:02X} declares body length "
            f"{body_length}, but {actual_body_length} body bytes are present",
            offset=offset,
        )

    body = bytes(view[header_size:])
    return message_type, subtype, body


def iter_session_records(
    data: bytes | bytearray | memoryview,
) -> Iterator[StreamRecord]:
    """Lazily yield records; duplicate protobuf scalar fields use last-one-wins semantics."""

    view = _as_view(data)
    total = len(view)
    pos = 0

    while pos < total:
        record_offset = pos

        tag, pos = _read_varint(
            view,
            pos,
            total,
            base_offset=0,
            what="outer field tag",
        )
        field_number = tag >> 3
        wire_type = tag & 0x07

        if field_number == 0:
            raise StreamFormatError(
                "outer field number 0 is invalid", offset=record_offset
            )
        if wire_type not in _VALID_WIRE_TYPES:
            raise StreamFormatError(
                f"invalid protobuf wire type {wire_type} for outer field {field_number}",
                offset=record_offset,
            )

        if field_number != 1:
            pos = _skip_value(
                view,
                pos,
                total,
                wire_type,
                field_start=record_offset,
                what=f"outer field {field_number}",
            )
            continue

        if wire_type != 2:
            raise StreamFormatError(
                f"outer field 1 must use wire type 2, got {wire_type}",
                offset=record_offset,
            )

        record_length, pos = _read_varint(
            view,
            pos,
            total,
            base_offset=0,
            what="outer field 1 record length",
        )
        if record_length > total - pos:
            raise StreamFormatError(
                f"record declares {record_length} bytes, "
                f"only {total - pos} bytes remain",
                offset=record_offset,
            )

        record_end = pos + record_length
        stream_time_ms = 0
        raw_message: bytes | None = None
        message_offset: int | None = None

        while pos < record_end:
            field_offset = pos
            record_tag, pos = _read_varint(
                view,
                pos,
                record_end,
                base_offset=0,
                what="record field tag",
                record_offset=record_offset,
            )
            record_field = record_tag >> 3
            record_wire = record_tag & 0x07

            if record_field == 0:
                raise StreamFormatError(
                    "record field number 0 is invalid",
                    offset=field_offset,
                    record_offset=record_offset,
                )
            if record_wire not in _VALID_WIRE_TYPES:
                raise StreamFormatError(
                    f"invalid protobuf wire type {record_wire} "
                    f"for record field {record_field}",
                    offset=field_offset,
                    record_offset=record_offset,
                )

            if record_field == 2:
                if record_wire != 0:
                    raise StreamFormatError(
                        f"record field 2 (stream_time_ms) must use wire type 0, "
                        f"got {record_wire}",
                        offset=field_offset,
                        record_offset=record_offset,
                    )
                stream_time_ms, pos = _read_varint(
                    view,
                    pos,
                    record_end,
                    base_offset=0,
                    what="record field 2 (stream_time_ms)",
                    record_offset=record_offset,
                )
            elif record_field == 3:
                if record_wire != 2:
                    raise StreamFormatError(
                        f"record field 3 (message) must use wire type 2, "
                        f"got {record_wire}",
                        offset=field_offset,
                        record_offset=record_offset,
                    )
                message_length, pos = _read_varint(
                    view,
                    pos,
                    record_end,
                    base_offset=0,
                    what="record field 3 message length",
                    record_offset=record_offset,
                )
                if message_length > record_end - pos:
                    raise StreamFormatError(
                        f"record field 3 declares {message_length} message bytes, "
                        f"only {record_end - pos} bytes remain in record",
                        offset=field_offset,
                        record_offset=record_offset,
                    )
                message_offset = pos
                raw_message = bytes(view[pos : pos + message_length])
                pos += message_length
            else:
                pos = _skip_value(
                    view,
                    pos,
                    record_end,
                    record_wire,
                    field_start=field_offset,
                    what=f"record field {record_field}",
                    record_offset=record_offset,
                )

        if raw_message is None or message_offset is None:
            raise StreamFormatError(
                "record is missing field 3 (message)",
                offset=record_offset,
            )
        if not raw_message:
            raise StreamFormatError(
                "record field 3 message is empty",
                offset=message_offset,
                record_offset=record_offset,
            )

        try:
            message_type, subtype, body = parse_session_message(
                raw_message, offset=message_offset
            )
        except StreamFormatError as exc:
            if exc.record_offset is None:
                raise StreamFormatError(
                    exc.detail,
                    offset=exc.offset,
                    record_offset=record_offset,
                ) from exc
            raise

        yield StreamRecord(
            offset=record_offset,
            stream_time_ms=stream_time_ms,
            message_type=message_type,
            subtype=subtype,
            body=body,
            raw_message=raw_message,
        )


def summarize_session(
    data: bytes | bytearray | memoryview,
) -> dict[str, object]:
    """Return lightweight diagnostic statistics for a session stream."""

    record_count = 0
    first_time_ms: int | None = None
    last_time_ms: int | None = None
    min_time_ms: int | None = None
    max_time_ms: int | None = None
    message_counts: dict[int, int] = {}

    for record in iter_session_records(data):
        timestamp = record.stream_time_ms
        if first_time_ms is None:
            first_time_ms = timestamp
            min_time_ms = timestamp
            max_time_ms = timestamp
        last_time_ms = timestamp
        if timestamp < min_time_ms:  # type: ignore[operator]
            min_time_ms = timestamp
        if timestamp > max_time_ms:  # type: ignore[operator]
            max_time_ms = timestamp

        message_counts[record.message_type] = (
            message_counts.get(record.message_type, 0) + 1
        )
        record_count += 1

    return {
        "record_count": record_count,
        "first_time_ms": first_time_ms,
        "last_time_ms": last_time_ms,
        "min_time_ms": min_time_ms,
        "max_time_ms": max_time_ms,
        "message_counts": {
            message_type: message_counts[message_type]
            for message_type in sorted(message_counts)
        },
    }
