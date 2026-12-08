from __future__ import annotations

from pprint import pformat

from cross_tree_reads import EXEMPT, uncovered_reads
from guard_paths import REPO
from package_units import gate_manifest


def _found() -> set[tuple[str, str]]:
    found = uncovered_reads(REPO, gate_manifest(REPO, cpu_count=1, jobs=1))
    return {(file, read) for file, missed in found.items() for read in missed}


def _exempt() -> set[tuple[str, str]]:
    return {(file, read) for file, reasons in EXEMPT.items() for read in reasons}


def _unexplained(*, guards: bool) -> list[tuple[str, str]]:
    return sorted(pair for pair in _found() - _exempt() if pair[0].startswith("tests/guards/") is guards)


def test_package_tests_read_only_what_their_unit_hashes() -> None:
    found = _unexplained(guards=False)
    assert found == [], "move these tests to tests/guards/<package>/ (see 01-design.md):\n" + pformat(found)


def test_guard_tests_read_only_what_the_guards_unit_hashes() -> None:
    found = _unexplained(guards=True)
    assert found == [], "a guard reads outside GUARDS_INPUTS and the shared inputs:\n" + pformat(found)


def test_every_exemption_names_an_existing_file_with_a_reason() -> None:
    for path, reasons in EXEMPT.items():
        assert (REPO / path).is_file() and reasons, path
        assert all(reason.strip() for reason in reasons.values()), path


def test_every_exemption_still_silences_a_finding() -> None:
    assert sorted(_exempt() - _found()) == [], "stale EXEMPT entries: remove them"
