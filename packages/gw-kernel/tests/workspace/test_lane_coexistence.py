"""Several OKF lanes install into one bundle without disturbing each other.

Moved from doc-wiki-okf's and work-tracker-okf's `tests/test_init.py`, where
each sat behind `pytest.importorskip` because the sibling lane is not that
package's dependency (D-007). gw-kernel installs every lane into the workspace
bundle, so all of them are in its runtime closure and nothing here skips.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from code_wiki_okf.init import install_bundle as install_code_wiki
from doc_wiki_okf.init import install_bundle as install_doc_wiki
from doc_wiki_okf.resources import SEED_RELATIVE_PATHS as DOC_WIKI_SEEDS
from okf_ext.tags import load_vocabulary, vocabulary_rule
from okf_io import load_bundle, validate
from work_tracker_okf.compose import rule_set
from work_tracker_okf.init import install_bundle as install_work_tracker
from work_tracker_okf.items import IGNORE
from work_tracker_okf.resources import SEED_RELATIVE_PATHS as WORK_TRACKER_SEEDS

_TODAY = date(2026, 1, 1)


def test_doc_wiki_install_is_additive_over_a_bundle_code_wiki_okf_already_created(tmp_path: Path) -> None:
    """Multiple tier-3 packages are designed to share one bundle. Neither
    package's members are disturbed by the other's install."""
    root = tmp_path / "bundle"
    install_code_wiki(root, today=_TODAY, dry_run=False)
    sibling = (root / "schema/Package.schema.json").read_bytes()

    result = install_doc_wiki(root, today=_TODAY, dry_run=False)
    assert result.ok
    assert result.scaffold.written == ()  # the scaffold was already there
    assert set(result.install.written) == set(DOC_WIKI_SEEDS)
    assert (root / "schema/Package.schema.json").read_bytes() == sibling
    assert (root / "schema/Tutorial.schema.json").is_file()


def test_work_tracker_okf_and_doc_wiki_okf_coexist(tmp_path: Path) -> None:
    """The collision this module used to trigger is gone: `work_tracker_okf`
    and `doc_wiki_okf` now ship their fragment files under distinct
    bundle-relative paths (`_fragments.work_tracker.yaml` and
    `_fragments.doc_wiki.yaml`), so `plan_install`'s byte-ownership model never
    sees the two packages disagree about one path. Installing both into the
    same root succeeds regardless of order."""
    root = tmp_path / "bundle"
    install_work_tracker(root, today=_TODAY, dry_run=False)

    result = install_doc_wiki(root, today=_TODAY, dry_run=False)
    assert result.ok
    assert (root / "sections/_fragments.work_tracker.yaml").is_file()
    assert (root / "sections/_fragments.doc_wiki.yaml").is_file()


def test_work_tracker_install_is_additive_over_a_bundle_code_wiki_okf_already_created(tmp_path: Path) -> None:
    """Three tier-3 packages are designed to share one bundle. Neither
    package's members are disturbed by the other's install."""
    root = tmp_path / "bundle"
    install_code_wiki(root, today=_TODAY, dry_run=False)
    sibling = (root / "schema/Package.schema.json").read_bytes()

    result = install_work_tracker(root, today=_TODAY, dry_run=False)
    assert result.ok
    assert result.scaffold.written == ()  # the scaffold was already there
    assert set(result.install.written) == set(WORK_TRACKER_SEEDS)
    assert (root / "schema/Package.schema.json").read_bytes() == sibling
    assert (root / "schema/Epic.schema.json").is_file()


def test_two_lanes_share_one_bundle_and_the_merged_vocabulary_validates_clean(tmp_path: Path) -> None:
    """The archived co-existence spec's done-when, restated with the
    vocabulary in it: two tier-3 packages install into one bundle, one of them
    contributes tags, and the shared bundle is clean under both lanes' rules."""
    root = tmp_path / "bundle"
    install_code_wiki(root, today=_TODAY, dry_run=False)
    sibling = (root / "schema/Package.schema.json").read_bytes()

    result = install_work_tracker(root, today=_TODAY, dry_run=False)
    assert result.ok
    assert result.vocabulary is not None
    assert result.vocabulary.added == ("perf", "security")
    assert (root / "schema/Package.schema.json").read_bytes() == sibling

    vocab = load_vocabulary(root / "tags.yaml")
    assert {"perf", "security"} <= vocab.allowed

    bundle = load_bundle(root, ignore=IGNORE)
    report = validate(
        bundle,
        today=_TODAY,
        extra_rules=[*rule_set(root), vocabulary_rule(vocab)],
    )
    assert [f"{f.code} {f.path}: {f.message}" for f in report.errors] == []
