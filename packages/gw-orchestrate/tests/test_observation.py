"""`observe()`: everything one orchestrate run reads, gathered once."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.provenance import default_base
from gw_kernel.workspace.repos import ItemRepo
from gw_orchestrate import commands as orchestrate
from gw_orchestrate import observation
from gw_pipeline.execute_return import journal_path
from test_orchestrate_holds import _ledger
from test_orchestrate_shell import _git_repo, _workspace, _write
from work_tracker_okf import decisions

EPIC = "work/epic-x"
CHILD = f"{EPIC}/children/feature-a"
BUG = f"{EPIC}/children/bug-held"
SIBLING = f"{EPIC}/children/feature-b"
OUTSIDE = "work/feature-outside"


def _declaring(tmp_path: Path, code: Path):
    return _workspace(
        tmp_path / "workspace",
        f"version: 1\nrepositories:\n  code:\n    path: {json.dumps(str(code))}\n",
    )


def _epic(layout, *, child_extra: str = "") -> None:
    _write(layout, EPIC, type="Epic", phase="execute", work_status="in-progress", affects=())
    _write(layout, CHILD, phase="plan", extra=child_extra)
    _write(layout, SIBLING, phase="plan", affects=("packages/b",))


def test_override_maps_every_item_and_resolves_nothing_authored(tmp_path: Path, monkeypatch) -> None:
    code = _git_repo(tmp_path / "code")
    layout = _workspace(tmp_path / "workspace")
    _epic(layout, child_extra="repo: missing\n")
    _write(layout, OUTSIDE, phase="finish", work_status="in-progress")
    monkeypatch.setattr(observation, "resolve_item_repo", lambda *args, **kwargs: pytest.fail("must not resolve"))
    live = (orchestrate.session_name(OUTSIDE, "Feature", "finish"),)

    seen = observation.observe(layout, EPIC, repo=code, live=live)

    repositories = seen.repositories
    assert set(repositories.item_repos) == set(seen.items.by_path)
    assert set(repositories.item_repos.values()) == {ItemRepo(None, code.resolve(), "flag")}
    assert repositories.override == ItemRepo(None, code, "flag")
    assert repositories.root == repositories.override
    assert repositories.code_repo == str(code)
    assert repositories.code_repo_name is None
    assert repositories.code_repo_source is None
    assert repositories.refusals == {}
    assert repositories.notes == ()
    assert OUTSIDE in seen.finish_plans
    assert seen.live == live


def test_undeclared_descendant_repo_refuses_only_that_item(tmp_path: Path) -> None:
    layout = _declaring(tmp_path, _git_repo(tmp_path / "code"))
    _epic(layout, child_extra="repo: missing\n")

    repositories = observation.observe(layout, EPIC).repositories

    assert {path: item.kind for path, item in repositories.refusals.items()} == {CHILD: "invalid"}
    assert SIBLING in repositories.item_repos
    assert CHILD not in repositories.item_repos
    assert repositories.override is None
    assert (repositories.code_repo_name, repositories.code_repo_source) == ("code", "sole")


@pytest.mark.parametrize("unresolvable", [False, True])
def test_live_finish_outside_subtree_resolves_its_own_repository(
    tmp_path: Path, monkeypatch, unresolvable: bool
) -> None:
    layout = _declaring(tmp_path, _git_repo(tmp_path / "code"))
    _write(layout, EPIC, type="Epic", phase="execute", work_status="in-progress", affects=())
    _write(layout, CHILD, phase="finish", work_status="in-progress")
    _write(layout, OUTSIDE, phase="plan")
    if unresolvable:
        resolve = observation.resolve_item_repo

        def failing(layout_, item, items, **kwargs):
            if item.path == CHILD:
                raise WorkspaceError("unresolvable live member")
            return resolve(layout_, item, items, **kwargs)

        monkeypatch.setattr(observation, "resolve_item_repo", failing)
    live = (orchestrate.session_name(CHILD, "Feature", "finish"),)

    repositories = observation.observe(layout, OUTSIDE, repo_name="code", live=live).repositories

    assert repositories.item_repos[OUTSIDE].source == "flag"
    assert repositories.item_repos[EPIC].source == "sole"
    if unresolvable:
        assert CHILD not in repositories.item_repos
        assert repositories.refusals == {}
    else:
        assert repositories.item_repos[CHILD].source == "sole"


def test_pending_return_refusal_wins_over_repository_refusal(tmp_path: Path) -> None:
    layout = _declaring(tmp_path, _git_repo(tmp_path / "code"))
    _epic(layout, child_extra="repo: missing\n")
    journal = journal_path(layout, CHILD)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("{}", encoding="utf-8", newline="")

    repositories = observation.observe(layout, EPIC).repositories

    assert repositories.refusals[CHILD].reason == "execute return is pending; inspect or resume before dispatch"


def test_observe_unknown_root_is_empty_not_an_error(tmp_path: Path) -> None:
    code = _git_repo(tmp_path / "code")
    layout = _declaring(tmp_path, code)
    _write(layout, OUTSIDE)

    seen = observation.observe(layout, "work/missing")
    result = orchestrate.run_orchestrate(layout, "work/missing")

    assert seen.ledgers.for_path("work/missing") is None
    assert seen.places.default_base == default_base(code.resolve())
    assert result.decisions_owner_path is None
    assert result.decisions_ledger_path is None
    assert result.open_decisions == ()
    assert result.holds == ()


def test_each_ledger_is_read_once_per_run(tmp_path: Path, monkeypatch) -> None:
    layout = _declaring(tmp_path, _git_repo(tmp_path / "code"))
    _write(layout, EPIC, type="Epic", phase="execute", work_status="in-progress")
    # A Bug owns no ledger of its own: the epic's holds it.
    _write(layout, BUG, type="Bug", phase="execute", work_status="accepted")
    _ledger(layout, EPIC, f"## D-007 — stop?\nstatus: open\naffects: [{BUG}]\nhold: skip\nphase: execute\n")
    reads: Counter[Path] = Counter()
    load = decisions.load

    def counted(path):
        reads[path] += 1
        return load(path)

    monkeypatch.setattr(decisions, "load", counted)

    result = orchestrate.run_orchestrate(layout, EPIC)

    assert reads and set(reads.values()) == {1}
    assert [hold.decision.id for hold in result.holds] == ["D-007"]
    assert [decision.id for decision in result.open_decisions] == ["D-007"]
    [blocked] = [item for item in result.blocked if item.kind == "decisions"]
    assert blocked.path == BUG and "D-007" in blocked.reason
