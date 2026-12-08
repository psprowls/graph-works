"""A no-bare-python3 tripwire over the justfile and the auto-drive skill.

`scripts/preflight.sh`'s own suite is `scripts/tests/test_preflight.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

from guard_paths import REPO as ROOT

BARE = re.compile(r"(?<![\w./-])python3(?![\w.-])")


def _bare_hits(path: Path) -> list[str]:
    hits = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("#!"):
            continue
        if BARE.search(line):
            hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    return hits


def test_no_bare_python3_in_justfile_or_auto_drive() -> None:
    files = [ROOT / "justfile"] + [
        p
        for p in (ROOT / "plugins" / "gw" / "skills" / "auto-drive").rglob("*")
        if p.is_file() and p.suffix in {".md", ".sh", ".py"}
    ]
    hits = [hit for f in files for hit in _bare_hits(f)]
    assert hits == []
