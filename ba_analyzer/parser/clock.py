"""Calibrate stream time against the formal battle clock (feature 1.1).

The phase message ``0x00 0x98`` with one-byte body ``0x14`` is an observed
battle-start marker.  No hard-coded 60-second offset is used.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .stream_parser import StreamRecord


class ClockCalibrationError(ValueError):
    pass


@dataclass(frozen=True)
class PhaseChange:
    stream_time_ms: int
    phase: int


@dataclass(frozen=True)
class ClockCalibration:
    battle_start_stream_ms: int
    phase_changes: tuple[PhaseChange, ...]
    stream_end_ms: int | None
    fight_start_unix: int | None
    declared_duration_s: float | None
    source: str = "phase:00/98:14"

    @property
    def battle_start_s(self) -> float:
        return self.battle_start_stream_ms / 1000.0

    @property
    def stream_duration_s(self) -> float | None:
        if self.stream_end_ms is None:
            return None
        return (self.stream_end_ms - self.battle_start_stream_ms) / 1000.0

    @property
    def duration_delta_s(self) -> float | None:
        if self.declared_duration_s is None or self.stream_duration_s is None:
            return None
        return self.stream_duration_s - self.declared_duration_s

    def battle_time_s(self, stream_time_ms: int) -> float:
        """Convert a stream timestamp; deployment-phase values are negative."""
        return (stream_time_ms - self.battle_start_stream_ms) / 1000.0

    def unix_to_battle_s(self, unix_time: int) -> float:
        if self.fight_start_unix is None:
            raise ClockCalibrationError("This replay has no usable FightStatistic.StartTime")
        return float(unix_time - self.fight_start_unix)

    def unix_to_stream_ms(self, unix_time: int) -> int:
        return round(self.battle_start_stream_ms + self.unix_to_battle_s(unix_time) * 1000)

    def as_dict(self) -> dict[str, object]:
        return {
            "status": "calibrated",
            "source": self.source,
            "battle_start_stream_ms": self.battle_start_stream_ms,
            "battle_start_s": self.battle_start_s,
            "stream_end_ms": self.stream_end_ms,
            "stream_duration_s": self.stream_duration_s,
            "declared_duration_s": self.declared_duration_s,
            "duration_delta_s": self.duration_delta_s,
            "phase_changes": [
                {"stream_time_ms": change.stream_time_ms, "phase": change.phase}
                for change in self.phase_changes
            ],
        }


def calibrate_clock(
    records: Iterable[StreamRecord],
    *,
    fight_start_unix: int | None = None,
    declared_duration_s: float | None = None,
) -> ClockCalibration:
    """Consume records once and locate the observed formal battle-start phase."""
    phases: list[PhaseChange] = []
    battle_start: int | None = None
    stream_end: int | None = None
    for record in records:
        stream_end = record.stream_time_ms if stream_end is None else max(stream_end, record.stream_time_ms)
        if record.message_type == 0x00 and record.subtype == 0x98 and len(record.body) == 1:
            phase = record.body[0]
            phases.append(PhaseChange(record.stream_time_ms, phase))
            if phase == 0x14 and battle_start is None:
                battle_start = record.stream_time_ms
    if battle_start is None:
        raise ClockCalibrationError("No 0x00/0x98 phase message with body 0x14 was found")
    return ClockCalibration(
        battle_start_stream_ms=battle_start,
        phase_changes=tuple(phases),
        stream_end_ms=stream_end,
        fight_start_unix=fight_start_unix if fight_start_unix and fight_start_unix > 0 else None,
        declared_duration_s=declared_duration_s,
    )
