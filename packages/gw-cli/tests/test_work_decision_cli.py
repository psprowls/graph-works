"""Path-keyed decision commands and all-or-nothing JSON behavior."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from gw_cli import exit_codes
from gw_cli.cli import app
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[Path, str, str]:
    root = tmp_path / "works"
    assert runner.invoke(app, ["bootstrap", "--topic", "Demo", "--workspace", str(root)]).exit_code == 0
    epic_run = runner.invoke(
        app, ["work", "file", "--title", "Epic", "--kind", "Epic", "--summary", "d", "--workspace", str(root), "--json"]
    )
    epic = str(json.loads(epic_run.stdout)["path"])
    child_run = runner.invoke(
        app,
        [
            "work",
            "file",
            "--title",
            "Child",
            "--kind",
            "Bug",
            "--summary",
            "d",
            "--parent-path",
            epic,
            "--workspace",
            str(root),
            "--json",
        ],
    )
    child = str(json.loads(child_run.stdout)["path"])
    return root, epic, child


def add(root: Path, path: str, question: str = "q?") -> dict[str, object]:
    result = runner.invoke(
        app, ["work", "decision", "add", path, "--question", question, "--workspace", str(root), "--json"]
    )
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_add_uses_an_explicit_owner_and_requested_path(workspace: tuple[Path, str, str]) -> None:
    root, epic, child = workspace
    payload = add(root, child)
    assert payload["owner_path"] == epic
    assert payload["requested_path"] == child
    assert payload["applied"] is True and payload["rolled_back"] is False
    assert "epic_slug" not in payload and "resolved_from" not in payload


def test_list_counts_the_complete_ledger(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    add(root, epic, "a?")
    result = runner.invoke(
        app, ["work", "decision", "list", epic, "--status", "open", "--workspace", str(root), "--json"]
    )
    payload = json.loads(result.stdout)
    assert result.exit_code == 0
    assert [entry["question"] for entry in payload["entries"]] == ["a?"]
    assert payload["counts"]["total"] == 1


def test_answer_and_supersede_are_path_keyed(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    decision_id = str(add(root, epic)["entry"]["id"])  # type: ignore[index]
    answered = runner.invoke(
        app, ["work", "decision", "answer", epic, decision_id, "--answer", "yes", "--workspace", str(root), "--json"]
    )
    assert json.loads(answered.stdout)["entry"]["status"] == "answered"
    superseded = runner.invoke(
        app,
        [
            "work",
            "decision",
            "supersede",
            epic,
            decision_id,
            "--question",
            "q2?",
            "--answer",
            "no",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert json.loads(superseded.stdout)["superseded"] == decision_id


def test_refused_decision_emits_the_envelope(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "add",
            epic,
            "--question",
            "q?",
            "--status",
            "answered",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert result.exit_code == exit_codes.GENERIC
    doc = json.loads(result.stdout)
    assert set(doc) == {"error"}
    assert doc["error"]["reason"] == "refused"
    assert "refused" in doc["error"]["message"]
    assert result.stderr == ""


def test_overturn_files_a_path_native_follow_up(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    original = runner.invoke(
        app,
        [
            "work",
            "decision",
            "add",
            epic,
            "--question",
            "q?",
            "--status",
            "answered",
            "--answer",
            "a",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    decision_id = json.loads(original.stdout)["entry"]["id"]
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "overturn",
            epic,
            decision_id,
            "--answer",
            "reverse",
            "--follow-up-title",
            "Undo shape",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    payload = json.loads(result.stdout)
    assert result.exit_code == 0, result.output
    assert payload["follow_up"]["path"] == "work/tech-debt-undo-shape"
    assert payload["follow_up_filed"] is True


def test_unknown_path_is_ambiguous_and_emits_the_envelope(workspace: tuple[Path, str, str]) -> None:
    root, _epic, _child = workspace
    result = runner.invoke(
        app, ["work", "decision", "list", "work/feature-missing", "--workspace", str(root), "--json"]
    )
    assert result.exit_code == exit_codes.AMBIGUOUS
    doc = json.loads(result.stdout)
    assert set(doc) == {"error"} and doc["error"]["reason"] == "unresolved"


def test_add_files_a_skip_hold_on_the_entry_phase(workspace: tuple[Path, str, str]) -> None:
    root, _epic, child = workspace
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "add",
            child,
            "--question",
            "stop?",
            "--hold",
            "skip",
            "--phase",
            "entry",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.stdout)["entry"]
    assert (entry["status"], entry["hold"], entry["phase"], entry["checkpoint"], entry["affects"]) == (
        "open",
        "skip",
        "entry",
        None,
        [child],
    )


def test_a_hold_phase_mismatch_is_a_refusal_envelope(workspace: tuple[Path, str, str]) -> None:
    root, _epic, child = workspace
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "add",
            child,
            "--question",
            "stop?",
            "--hold",
            "skip",
            "--phase",
            "execute",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert result.exit_code != 0
    assert "hold-phase-mismatch" in result.output


def test_an_unknown_hold_shape_is_an_unresolved_target(workspace: tuple[Path, str, str]) -> None:
    root, _epic, child = workspace
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "add",
            child,
            "--question",
            "q",
            "--hold",
            "pause",
            "--phase",
            "entry",
            "--workspace",
            str(root),
        ],
    )
    assert result.exit_code == exit_codes.AMBIGUOUS


def test_plain_decisions_render_null_hold_keys(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    entry = add(root, epic)["entry"]
    assert isinstance(entry, dict)
    assert (entry["hold"], entry["phase"], entry["checkpoint"]) == (None, None, None)


def test_add_park_copies_the_checkpoint_file(workspace: tuple[Path, str, str]) -> None:
    root, _epic, child = workspace
    page = root / "okf" / f"{child}.md"
    page.write_text(
        page.read_text(encoding="utf-8").replace("---\n", "---\nphase: design\n", 1),
        encoding="utf-8",
        newline="",
    )
    draft = root / "draft.md"
    draft.write_text(
        f"---\ntitle: Checkpoint\nitem: {child}\ndecision: pending\nphase: design\n"
        "dispatch_key: design-child\nbranch: feature/child\nworktree: /tmp/wt\nbase: main\n"
        "head: none\ncreated: 2026-09-13T10:00:00Z\n---\n\n"
        "## Completed work\n\nhalf\n\n## Remaining actions\n\nrest\n\n"
        "## Question\n\nwhich?\n\n## Placement\n\nclean\n\n## Validation evidence\n\nnone run\n",
        encoding="utf-8",
        newline="",
    )
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "add",
            child,
            "--question",
            "which?",
            "--hold",
            "park",
            "--phase",
            "design",
            "--checkpoint",
            str(draft),
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.stdout)["entry"]
    assert entry["hold"] == "park"
    assert entry["checkpoint"] == f"/{child}/references/01-design-checkpoint-D-001.md"
    checkpoint = root / "okf" / entry["checkpoint"].lstrip("/")
    assert checkpoint.read_text(encoding="utf-8") == draft.read_text(encoding="utf-8").replace(
        "decision: pending", "decision: D-001"
    )


def _answered(root: Path, path: str) -> str:
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "add",
            path,
            "--question",
            "q?",
            "--status",
            "answered",
            "--answer",
            "yes",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    return str(json.loads(result.stdout)["entry"]["id"])


def test_amend_returns_the_amended_entry(workspace: tuple[Path, str, str]) -> None:
    root, epic, child = workspace
    decision_id = _answered(root, epic)
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "amend",
            child,
            decision_id,
            "--answer",
            "yes, behind a flag",
            "--note",
            "scoped",
            "--affects",
            child,
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["owner_path"] == epic and payload["requested_path"] == child
    assert payload["entry"]["id"] == decision_id and payload["entry"]["status"] == "answered"
    assert payload["entry"]["affects"] == [child]
    assert "**Amended:**" in payload["entry"]["prose"] and "Previously: yes" in payload["entry"]["prose"]
    assert payload["superseded"] is None and payload["applied"] is True


def test_amend_human_output_names_the_verb(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    decision_id = _answered(root, epic)
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "amend",
            epic,
            decision_id,
            "--answer",
            "no",
            "--note",
            "reversed wording",
            "--workspace",
            str(root),
        ],
    )
    assert result.exit_code == 0, result.output
    assert f"[ok] amended {decision_id}  status=answered" in result.stdout


def test_amend_refusal_exits_nonzero_with_the_literal(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    decision_id = _answered(root, epic)
    result = runner.invoke(
        app,
        [
            "work",
            "decision",
            "amend",
            epic,
            decision_id,
            "--answer",
            "yes",
            "--note",
            "same",
            "--workspace",
            str(root),
            "--json",
        ],
    )
    assert result.exit_code == exit_codes.GENERIC
    doc = json.loads(result.stdout)
    assert doc["error"]["reason"] == "refused"
    assert doc["error"]["payload"]["refusal"] == "answer-unchanged"


@pytest.mark.parametrize(
    "verb",
    [
        ["add", "--question", "another?"],
        ["answer", "D-001", "--answer", "yes"],
        ["amend", "D-001", "--answer", "yes", "--note", "n"],
        ["supersede", "D-001", "--question", "again?", "--answer", "no"],
        ["overturn", "D-001", "--answer", "no", "--follow-up-title", "Redo it"],
    ],
    ids=lambda verb: verb[0],
)
def test_write_verbs_refuse_a_non_utf8_ledger_and_leave_its_bytes(
    workspace: tuple[Path, str, str], verb: list[str]
) -> None:
    root, epic, _child = workspace
    add(root, epic)
    ledger = root / "okf" / epic / "references" / "00-decisions.md"
    damaged = ledger.read_bytes() + b"\ncaf\xe9\n"
    ledger.write_bytes(damaged)
    result = runner.invoke(app, ["work", "decision", verb[0], epic, *verb[1:], "--workspace", str(root)])
    assert result.exit_code != 0
    assert "re-save it as UTF-8; nothing was written" in result.output
    assert ledger.read_bytes() == damaged


def test_list_reports_a_non_utf8_ledger(workspace: tuple[Path, str, str]) -> None:
    root, epic, _child = workspace
    add(root, epic)
    ledger = root / "okf" / epic / "references" / "00-decisions.md"
    ledger.write_bytes(ledger.read_bytes() + b"\ncaf\xe9\n")
    result = runner.invoke(app, ["work", "decision", "list", epic, "--workspace", str(root), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert [entry["id"] for entry in payload["entries"]] == ["D-001"]
    assert any("not valid UTF-8" in warning for warning in payload["warnings"])
