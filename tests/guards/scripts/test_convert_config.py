"""The routing hook's extractor, pinned to the copy `scripts/tests/test_convert_config.py` runs."""

from __future__ import annotations

from guard_paths import REPO

HOOK = REPO / "plugins" / "gw" / "hooks" / "skill-doc-routing"
HOOK_EXTRACTOR = r's/.*"bundle_dir"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'


def test_hook_extractor_constant_is_still_verbatim_in_the_hook_source() -> None:
    assert HOOK.is_file(), f"{HOOK} is missing"
    assert HOOK_EXTRACTOR in HOOK.read_text(encoding="utf-8")
