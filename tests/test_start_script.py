from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "start.sh"


@unittest.skipUnless(shutil.which("bash"), "bash is not available")
class StartScriptTests(unittest.TestCase):
    def test_script_is_executable_and_valid_bash(self) -> None:
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        subprocess.run(["bash", "-n", str(SCRIPT)], cwd=ROOT, check=True)

    def test_help_is_available_without_starting_a_server(self) -> None:
        result = subprocess.run(
            [str(SCRIPT), "--help"], cwd=ROOT, check=True, capture_output=True, text=True, timeout=10
        )
        self.assertIn("--no-browser", result.stdout)
        self.assertIn("--skip-setup", result.stdout)
        self.assertIn("127.0.0.1", result.stdout)

    def test_invalid_port_fails_before_setup(self) -> None:
        result = subprocess.run(
            [str(SCRIPT), "--port", "invalid", "--no-browser"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid port", result.stderr)


if __name__ == "__main__":
    unittest.main()
