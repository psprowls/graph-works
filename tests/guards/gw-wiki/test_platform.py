"""`gw util platform`'s lock-site claim, checked against the packages that own the sites."""

from __future__ import annotations

from guard_paths import REPO
from gw_wiki.util.platform import LOCK_SITES


def test_every_named_lock_site_still_imports_the_portable_lock_helper() -> None:
    """The detail names three files. If one stops importing `okf_ext.locking`
    this report is stale and must be updated with it."""
    for site in LOCK_SITES:
        matches = list(REPO.glob(f"packages/*/src/{site}"))
        assert matches, site
        assert "okf_ext.locking" in matches[0].read_text(encoding="utf-8")
