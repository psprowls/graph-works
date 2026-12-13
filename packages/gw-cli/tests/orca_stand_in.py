"""A stand-in `orca` that records the command it was given and answers like Orca's `terminal create`. POSIX only.

Plain functions imported by name, following `helpers.py`. Never run the real `orca` in a test.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_ORCA = f"""#!{sys.executable}
import json, os, sys
with open(os.environ["STAND_IN_ORCA_RECORD"], "w", encoding="utf-8", newline="\\n") as handle:
    json.dump(sys.argv[1:], handle)
code = os.environ.get("STAND_IN_ORCA_ERROR")
if code:
    body = {{"id": "x", "ok": False, "error": {{"code": code, "message": "stand-in " + code}}}}
    sys.stdout.write(json.dumps(body))
    sys.exit(1)
body = {{"id": "x", "ok": True, "result": {{"terminal": {{"handle": "term_stand_in"}}}}}}
sys.stdout.write(json.dumps(body))
"""


def install_orca(directory: Path) -> Path:
    """Write the stand-in `orca` into `directory`; return it."""
    directory.mkdir(parents=True, exist_ok=True)
    program = directory / "orca"
    program.write_text(_ORCA, encoding="utf-8", newline="\n")
    program.chmod(0o755)
    return directory


def recorded_argv(record: Path) -> list[str]:
    """The arguments the stand-in `orca` was started with."""
    argv = json.loads(record.read_text(encoding="utf-8"))
    assert isinstance(argv, list)
    return [str(arg) for arg in argv]


def option_value(argv: list[str], option: str) -> str:
    """The value that follows `option` in `argv`."""
    return argv[argv.index(option) + 1]
