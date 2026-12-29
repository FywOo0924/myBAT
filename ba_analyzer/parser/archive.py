"""Safe, extraction-free access to a Broken Arrow ``.replay.zip`` archive."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any
import zipfile


class ReplayFormatError(ValueError):
    """The replay container or one of its required JSON documents is invalid."""


def _member_path(name: str) -> str:
    """Validate and normalize a manifest-declared ZIP member path."""
    if not name or "\\" in name or name.startswith("/"):
        raise ReplayFormatError(f"Unsafe or empty replay member path: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ReplayFormatError(f"Unsafe replay member path: {name!r}")
    return path.as_posix()


def _json_object(raw: bytes, member: str) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReplayFormatError(f"Invalid JSON in {member}: {exc}") from exc
    if not isinstance(value, dict):
        raise ReplayFormatError(f"Expected a JSON object in {member}")
    return value


@dataclass(frozen=True)
class ReplayBundle:
    """The four JSON documents plus lazy access to the binary stream."""

    path: Path
    manifest: dict[str, Any]
    metadata: dict[str, Any]
    players: dict[str, Any]
    replay_model: dict[str, Any]

    @property
    def fight_id(self) -> int:
        try:
            return int(self.metadata["fightId"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ReplayFormatError("metadata.json has no valid fightId") from exc

    @property
    def format_version(self) -> int:
        try:
            return int(self.manifest["formatVersion"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ReplayFormatError("manifest.json has no valid formatVersion") from exc

    def read_stream(self) -> bytes:
        """Read ``session.bin`` without extracting archive members to disk."""
        member = _member_path(str(self.manifest.get("streamPath", "")))
        with zipfile.ZipFile(self.path) as archive:
            try:
                return archive.read(member)
            except KeyError as exc:
                raise ReplayFormatError(f"Replay stream is missing: {member}") from exc

    def sha256(self) -> str:
        digest = hashlib.sha256()
        with self.path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()


class ReplayArchive:
    """Load and validate the replay container without unpacking it."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()

    def load(self, *, check_crc: bool = False) -> ReplayBundle:
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        try:
            with zipfile.ZipFile(self.path) as archive:
                names = [item.filename for item in archive.infolist()]
                if len(names) != len(set(names)):
                    raise ReplayFormatError("Replay ZIP contains duplicate member names")
                if check_crc:
                    corrupt = archive.testzip()
                    if corrupt is not None:
                        raise ReplayFormatError(f"CRC validation failed for {corrupt}")
                try:
                    manifest = _json_object(archive.read("manifest.json"), "manifest.json")
                except KeyError as exc:
                    raise ReplayFormatError("Replay has no manifest.json") from exc

                version = manifest.get("formatVersion")
                if version != 1:
                    raise ReplayFormatError(f"Unsupported replay formatVersion: {version!r}")

                documents: dict[str, dict[str, Any]] = {}
                for key, member_name in (
                    ("metadata", "metadata.json"),
                    ("players", "players.json"),
                    ("replay_model", "replay_model.json"),
                ):
                    manifest_key = {
                        "metadata": "metadataPath",
                        "players": "playersPath",
                        "replay_model": "replayModelPath",
                    }[key]
                    declared = manifest.get(manifest_key, member_name)
                    member = _member_path(str(declared))
                    try:
                        documents[key] = _json_object(archive.read(member), member)
                    except KeyError as exc:
                        raise ReplayFormatError(f"Required replay document is missing: {member}") from exc

                _member_path(str(manifest.get("streamPath", "")))
        except zipfile.BadZipFile as exc:
            raise ReplayFormatError(f"Not a valid replay ZIP: {self.path}") from exc

        return ReplayBundle(
            path=self.path,
            manifest=manifest,
            metadata=documents["metadata"],
            players=documents["players"],
            replay_model=documents["replay_model"],
        )


def load_replay(path: str | Path, *, check_crc: bool = False) -> ReplayBundle:
    """Convenience wrapper used by the CLI and tests."""
    return ReplayArchive(path).load(check_crc=check_crc)
