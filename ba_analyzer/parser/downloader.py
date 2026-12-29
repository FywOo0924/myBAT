"""Download public replays from the official fixed CDN, with atomic validation."""

from __future__ import annotations

import os
from pathlib import Path
import urllib.error
import urllib.request

from .archive import ReplayFormatError, load_replay


PUBLIC_REPLAY_CDN = "https://pub-a42fc71ab912452e8518924f70e2d5b4.r2.dev"
DEFAULT_MAX_REPLAY_BYTES = 512 * 1024 * 1024


class ReplayDownloadError(RuntimeError):
    pass


def download_public_replay(
    fight_id: int,
    output_dir: str | Path = "samples",
    *,
    overwrite: bool = False,
    timeout_s: float = 120.0,
    max_bytes: int = DEFAULT_MAX_REPLAY_BYTES,
) -> Path:
    """Download one public fight, validate its fight ID/container, then atomically save it."""
    if isinstance(fight_id, bool) or not isinstance(fight_id, int) or fight_id <= 0:
        raise ValueError("fight_id must be a positive integer")
    if max_bytes <= 0 or timeout_s <= 0:
        raise ValueError("max_bytes and timeout_s must be positive")

    directory = Path(output_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"fight_{fight_id}.replay.zip"
    if destination.exists() and not overwrite:
        try:
            bundle = load_replay(destination)
        except ReplayFormatError as exc:
            raise ReplayDownloadError(f"Existing replay is invalid: {destination}: {exc}") from exc
        if bundle.fight_id != fight_id:
            raise ReplayDownloadError(f"Existing file contains fight {bundle.fight_id}, not {fight_id}")
        return destination

    temporary = directory / f".fight_{fight_id}.replay.zip.part"
    url = f"{PUBLIC_REPLAY_CDN}/replays/fight_{fight_id}.replay.zip"
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "ba-analyzer/0.1", "Accept": "application/zip"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response, temporary.open("wb") as output:
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    declared_length = int(length)
                except (TypeError, ValueError) as exc:
                    raise ReplayDownloadError(f"Invalid Content-Length header: {length!r}") from exc
                if declared_length < 0:
                    raise ReplayDownloadError(f"Invalid Content-Length header: {length!r}")
                if declared_length > max_bytes:
                    raise ReplayDownloadError(f"Replay exceeds the {max_bytes}-byte download limit")
            total = 0
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                total += len(block)
                if total > max_bytes:
                    raise ReplayDownloadError(f"Replay exceeds the {max_bytes}-byte download limit")
                output.write(block)
        bundle = load_replay(temporary, check_crc=True)
        if bundle.fight_id != fight_id:
            raise ReplayDownloadError(f"Downloaded archive contains fight {bundle.fight_id}, not {fight_id}")
        os.replace(temporary, destination)
    except (urllib.error.URLError, TimeoutError, OSError, ReplayFormatError) as exc:
        raise ReplayDownloadError(f"Could not download public fight {fight_id}: {exc}") from exc
    finally:
        if temporary.exists():
            temporary.unlink()
    return destination
