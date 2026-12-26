"""Strict Antigravity plugin manifest & asset validation test."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from conftest import REPO_ROOT


def test_validate_plugin_strict() -> None:
    """scripts/validate_plugin.py --strict . exits cleanly with code 0."""
    script = REPO_ROOT / "scripts" / "validate_plugin.py"
    assert script.exists(), "scripts/validate_plugin.py is missing"

    proc = subprocess.run(
        [sys.executable, str(script), "--strict", "."],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, (
        f"validate_plugin.py --strict failed (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
