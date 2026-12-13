"""Shared fixtures for the `gw` CLI suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from gw_cli import json_output
from helpers import initialized_workspace as _initialized_workspace


@pytest.fixture(autouse=True)
def _fresh_json_mode() -> None:
    """Start every test outside JSON mode.

    The mode lives in context vars that only the root callback resets, so a
    prior `--json` invocation in the same worker would otherwise leak into a
    test that calls `exit_error` directly.
    """
    json_output.reset_json_mode()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A real, bootstrapped workspace — the smallest fixture that exercises the
    actual `--workspace` resolution and on-disk `.gw`/`okf` layout.

    `gw bootstrap` seeds `.gw/tags.yaml` with a starter vocabulary (`perf`,
    `security`) so a fresh workspace already has *something* to validate
    against. The `gw wiki tags` suite needs a workspace with no vocabulary at
    all to exercise the missing-file path, and every other test in that suite
    supplies its own vocabulary explicitly via `seed(..., vocabulary=...)` —
    so the starter file is removed here rather than left to shadow whichever
    vocabulary a test actually means to test against.
    """
    root = _initialized_workspace(tmp_path / "works")
    (root / ".gw" / "tags.yaml").unlink()
    return root


_STAND_IN = f"""#!{sys.executable}
import json, os, sys
record = {{
    "argv0": sys.argv[0],
    "args": sys.argv[1:],
    "cwd": os.getcwd(),
    "env": {{k: v for k, v in os.environ.items() if k.startswith("STAND_IN_")}},
    "stdin": sys.stdin.read(),
}}
with open(os.environ["STAND_IN_RECORD"], "w", encoding="utf-8", newline="\\n") as handle:
    json.dump(record, handle)
sys.stdout.write("out:" + os.environ.get("STAND_IN_SAY", "") + "\\n")
sys.stderr.write("err\\n")
sys.exit(int(os.environ.get("STAND_IN_EXIT", "0")))
"""


@pytest.fixture
def stand_in(tmp_path: Path) -> Path:
    """A directory holding a `claude` that records how it was started."""
    directory = tmp_path / "bin"
    directory.mkdir()
    claude = directory / "claude"
    claude.write_text(_STAND_IN, encoding="utf-8", newline="\n")
    claude.chmod(0o755)
    return directory
