from __future__ import annotations

import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ba_analyzer.parser.downloader import ReplayDownloadError, download_public_replay
from tests.helpers import write_replay


class FakeResponse(io.BytesIO):
    def __init__(self, payload: bytes, content_length: str | None = None):
        super().__init__(payload)
        self.headers = {}
        if content_length is not None:
            self.headers["Content-Length"] = content_length

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class DownloaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        source = write_replay(self.root / "source.zip")
        self.payload = source.read_bytes()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _download(self, fight_id: int = 42, **kwargs: object) -> Path:
        return download_public_replay(fight_id, self.root / "downloads", **kwargs)  # type: ignore[arg-type]

    def test_mock_download_is_validated_and_saved_atomically(self) -> None:
        response = FakeResponse(self.payload, str(len(self.payload)))
        with patch("ba_analyzer.parser.downloader.urllib.request.urlopen", return_value=response):
            result = self._download()
        self.assertEqual(result.name, "fight_42.replay.zip")
        self.assertEqual(result.read_bytes(), self.payload)
        self.assertEqual(list(result.parent.glob("*.part")), [])

    def test_downloaded_fight_id_mismatch_is_rejected(self) -> None:
        response = FakeResponse(self.payload, str(len(self.payload)))
        with patch("ba_analyzer.parser.downloader.urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(ReplayDownloadError, "contains fight 42"):
                self._download(fight_id=777)
        self.assertFalse((self.root / "downloads" / "fight_777.replay.zip").exists())
        self.assertEqual(list((self.root / "downloads").glob("*.part")), [])

    def test_invalid_content_length_is_wrapped_and_cleaned_up(self) -> None:
        response = FakeResponse(self.payload, "banana")
        with patch("ba_analyzer.parser.downloader.urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(ReplayDownloadError, "Content-Length"):
                self._download()
        self.assertEqual(list((self.root / "downloads").glob("*.part")), [])

    def test_corrupt_existing_file_has_consistent_error_type(self) -> None:
        destination = self.root / "downloads" / "fight_42.replay.zip"
        destination.parent.mkdir()
        destination.write_bytes(b"not a zip")
        with self.assertRaisesRegex(ReplayDownloadError, "Existing replay is invalid"):
            self._download()

    def test_invalid_fight_id_is_rejected_before_network(self) -> None:
        for value in (0, -1, True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self._download(fight_id=value)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
