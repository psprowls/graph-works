"""`scripts/check_text_io_explicit.py` run over the real tree, every package's `src` included.

The fixture-driven suite is `scripts/tests/test_check_text_io_explicit.py`.
"""

from __future__ import annotations

from check_text_io_explicit import find_violations
from guard_paths import REPO


def test_this_repository_has_no_implicit_text_io():
    """The property, asserted against the real tree rather than a fixture.

    `just check`'s `text-io` recipe is the primary gate; this is the same
    assertion inside the suite, so a regression fails `just test` too and does
    not wait for someone to run the full gate.
    """
    violations = find_violations(REPO)
    assert violations == [], "\n" + "\n".join(v.render() for v in violations)
