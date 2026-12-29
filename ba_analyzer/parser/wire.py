"""Internal bounded protobuf/primitive reader for semantic replay payloads."""

from __future__ import annotations

import struct
from typing import Iterator


class WireFormatError(ValueError):
    pass


class WireReader:
    def __init__(self, data: bytes | bytearray | memoryview):
        self.data = memoryview(data).cast("B")
        self.pos = 0

    @property
    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, count: int) -> bytes:
        if count < 0 or count > self.remaining:
            raise WireFormatError(f"Need {count} bytes at payload offset {self.pos}, only {self.remaining} remain")
        start = self.pos
        self.pos += count
        return bytes(self.data[start:self.pos])

    def byte(self) -> int:
        return self.take(1)[0]

    def varint(self) -> int:
        value = 0
        for index in range(10):
            byte = self.byte()
            if index == 9 and byte > 1:
                raise WireFormatError(f"Varint overflows uint64 at payload offset {self.pos - 10}")
            value |= (byte & 0x7F) << (index * 7)
            if byte < 0x80:
                return value
        raise WireFormatError("Varint exceeds 10 bytes")

    def signed(self) -> int:
        value = self.varint()
        return (value >> 1) ^ -(value & 1)

    def blob(self) -> bytes:
        return self.take(self.varint())

    def f32(self) -> float:
        return struct.unpack("<f", self.take(4))[0]

    def fields(self) -> "WireFields":
        fields: list[tuple[int, int | bytes]] = []
        while self.remaining:
            tag_offset = self.pos
            tag = self.varint()
            number, wire = tag >> 3, tag & 7
            if number == 0:
                raise WireFormatError(f"Invalid field number 0 at payload offset {tag_offset}")
            if wire == 0:
                value: int | bytes = self.varint()
            elif wire == 1:
                value = self.take(8)
            elif wire == 2:
                value = self.blob()
            elif wire == 5:
                value = self.take(4)
            else:
                raise WireFormatError(f"Unsupported wire type {wire} at payload offset {tag_offset}")
            fields.append((number, value))
        return WireFields(fields)


class WireFields:
    """Parsed fields with protobuf last-one-wins lookup semantics."""

    def __init__(self, values: list[tuple[int, int | bytes]]):
        self.values = values

    @classmethod
    def parse(cls, data: bytes) -> "WireFields":
        return WireReader(data).fields()

    def get(self, number: int) -> int | bytes | None:
        for field, value in reversed(self.values):
            if field == number:
                return value
        return None

    def int(self, number: int, default: int | None = None) -> int | None:
        value = self.get(number)
        return value if isinstance(value, int) else default

    def bytes(self, number: int) -> bytes | None:
        value = self.get(number)
        return value if isinstance(value, bytes) else None

    def need_int(self, number: int) -> int:
        value = self.int(number)
        if value is None:
            raise WireFormatError(f"Missing integer field {number}")
        return value

    def need_bytes(self, number: int) -> bytes:
        value = self.bytes(number)
        if value is None:
            raise WireFormatError(f"Missing bytes field {number}")
        return value

    def f32(self, number: int) -> float:
        value = self.bytes(number)
        if value is None or len(value) != 4:
            return 0.0
        return struct.unpack("<f", value)[0]

    def __iter__(self) -> Iterator[tuple[int, int | bytes]]:
        return iter(self.values)
