"""The structured refusal envelope for `gw work --json` (D-004/D-007).

A `--json` refusal must print a single-key `{"error": {...}}` document on
stdout and still exit non-zero -- see the design at
work/epic-work-mutation-performance-hygiene/children/bug-json-refusal-envelope.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
import typer.core
import typer.main
from gw_cli import exit_codes, json_output
from gw_cli.cli import app
from gw_cli.util_cli import archive as archive_module
from gw_cli.wiki_cli import maintenance
from okf_io import load
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "works"
    assert runner.invoke(app, ["bootstrap", "--topic", "Demo", "--workspace", str(root)]).exit_code == 0
    return root


def file_item(workspace: Path, title: str, *, kind: str = "Feature") -> str:
    args = ["work", "file", "--title", title, "--kind", kind, "--summary", "d", "--workspace", str(workspace), "--json"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    return str(json.loads(result.stdout)["path"])


@pytest.mark.parametrize(
    ("command", "literal_command"),
    (
        (("archive",), "archive"),
        (("wiki", "archive"), "wiki archive"),
        (("wiki", "proposal", "approve", "docs/explanations/a.md"), "wiki proposal approve"),
        (("wiki", "proposal", "reject", "docs/explanations/a.md"), "wiki proposal reject"),
        (
            (
                "wiki",
                "proposal",
                "file",
                "--type",
                "Explanation",
                "--title",
                "T",
                "--id",
                "s1",
                "--resource",
                "sources/a.md",
            ),
            "wiki proposal file",
        ),
    ),
)
def test_new_json_commands_envelope_missing_workspace_without_changing_human_error(
    tmp_path: Path, command: tuple[str, ...], literal_command: str
) -> None:
    """Removing a workspace resolver envelope would leave JSON consumers with no document."""
    missing = tmp_path / "missing"
    json_result = runner.invoke(app, [*command, "--json", "--workspace", str(missing)])
    human_result = runner.invoke(app, [*command, "--workspace", str(missing)])

    assert json_result.exit_code == exit_codes.NOT_INITIALIZED
    assert human_result.exit_code == exit_codes.NOT_INITIALIZED
    assert json_result.stderr == ""
    assert human_result.stderr.count("Error: ") == 1
    assert not missing.exists()
    assert human_result.stdout == ""
    assert json.loads(json_result.stdout) == {
        "error": {
            "command": literal_command,
            "reason": "workspace",
            "message": human_result.stderr.removeprefix("Error: ").rstrip("\n"),
            "exit_code": exit_codes.NOT_INITIALIZED,
            "payload": None,
        }
    }


def test_post_payload_refusal_carries_the_computed_refusals_in_the_envelope(workspace: Path) -> None:
    """A post-payload class refusal: `archive` against a target whose referrer
    set contains an unparseable document."""
    path = file_item(workspace, "Done", kind="Bug")
    from gw_cli.workspace_resolution import resolve_workspace

    layout = resolve_workspace(str(workspace))
    page = layout.bundle_dir / f"{path}.md"
    document = load(page)
    document.set("work_status", "resolved")
    document.save()
    sources_dir = layout.bundle_dir / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    sources_dir.joinpath("broken.md").write_text(
        f"---\ntitle: Broken\nbad: value: here\n---\n\nA link to [Done](../{path}.md).\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["work", "archive", path, "--workspace", str(workspace), "--json"])

    assert result.exit_code == exit_codes.GENERIC
    doc = json.loads(result.stdout)
    assert set(doc) == {"error"}
    error = doc["error"]
    assert error["reason"] == "refused"
    assert error["exit_code"] == exit_codes.GENERIC
    assert error["payload"] is not None
    assert error["payload"]["refusals"]
    assert any(r["path"] == "sources/broken.md" for r in error["payload"]["refusals"])


def test_pre_payload_failure_carries_a_null_payload(workspace: Path) -> None:
    """A pre-payload class failure: `next` against an unknown path."""
    result = runner.invoke(app, ["work", "next", "work/no-such-item", "--workspace", str(workspace), "--json"])

    assert result.exit_code == exit_codes.AMBIGUOUS
    doc = json.loads(result.stdout)
    assert set(doc) == {"error"}
    error = doc["error"]
    assert error["reason"] == "unresolved"
    assert error["payload"] is None
    assert error["exit_code"] == exit_codes.AMBIGUOUS


def test_success_and_refusal_are_structurally_discriminable(workspace: Path) -> None:
    """One success invocation and one refusal invocation of the same verb:
    `"error"` never appears in a success document, and a refusal document is
    exactly `{"error": ...}`."""
    success = runner.invoke(app, ["work", "next", "work/no-such-item-x", "--workspace", str(workspace)])
    assert success.exit_code != 0  # human mode, unaffected

    ok_path = file_item(workspace, "Alpha")
    success_doc = runner.invoke(app, ["work", "next", ok_path, "--workspace", str(workspace), "--json"])
    assert success_doc.exit_code == 0
    success_payload = json.loads(success_doc.stdout)
    assert "error" not in success_payload

    refusal = runner.invoke(app, ["work", "next", "work/no-such-item-x", "--workspace", str(workspace), "--json"])
    refusal_payload = json.loads(refusal.stdout)
    assert set(refusal_payload) == {"error"}


def _json_params(command: object, path: tuple[str, ...] = ()) -> list[tuple[str, object]]:
    """Every `--json` param in the tree, hidden commands included.

    `typer.core.TyperGroup`, not `click.Group`: this workspace's typer does not
    subclass click's types (see this package's AGENTS.md "typer.core vs click").
    The root is a `LazyRootGroup`, whose `.commands` loads every lazy sub-app.
    """
    found = [(" ".join(path), p) for p in getattr(command, "params", []) if "--json" in getattr(p, "opts", [])]
    if isinstance(command, typer.core.TyperGroup):
        for name, sub in command.commands.items():
            found.extend(_json_params(sub, (*path, name)))
    return found


def test_every_json_option_in_the_tree_uses_json_option() -> None:
    """Every `--json` anywhere under `gw` must be declared through
    `json_output.json_option()`, not a hand-rolled `typer.Option`, or the
    CLI-wide JSON mode is never recorded for that command."""
    params = _json_params(typer.main.get_command(app))
    # Typer wraps a declared callback in a fresh closure per command build
    # (`update_wrapper` preserves `__wrapped__`), so identity is checked against that.
    offenders = sorted(
        name
        for name, param in params
        if getattr(param.callback, "__wrapped__", param.callback) is not json_output._set_json_mode  # type: ignore[attr-defined]
    )
    assert offenders == [], f"--json must use json_output.json_option(): {offenders}"
    assert len(params) >= 40


def test_root_callback_resets_json_mode_before_the_next_command_parses(workspace: Path) -> None:
    """The root callback's reset must run before the subcommand's own option
    callback -- a `--json` refusal must not leak `True` into a following
    non-`--json` refusal in the same process (`CliRunner` runs both in one
    process, so a leaked ContextVar would otherwise carry over)."""
    first = runner.invoke(app, ["work", "next", "work/no-such-item", "--workspace", str(workspace), "--json"])
    assert first.exit_code == exit_codes.AMBIGUOUS
    assert json.loads(first.stdout)["error"]["reason"] == "unresolved"

    second = runner.invoke(app, ["work", "next", "work/no-such-item", "--workspace", str(workspace)])
    assert second.exit_code == exit_codes.AMBIGUOUS
    assert second.stdout == ""


def test_archive_json_refusal_carries_the_computed_refusals_in_the_envelope(workspace: Path) -> None:
    path = file_item(workspace, "Done", kind="Bug")
    from gw_cli.workspace_resolution import resolve_workspace

    layout = resolve_workspace(str(workspace))
    page = layout.bundle_dir / f"{path}.md"
    document = load(page)
    document.set("work_status", "resolved")
    document.save()
    sources_dir = layout.bundle_dir / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    sources_dir.joinpath("broken.md").write_text(
        f"---\ntitle: Broken\nbad: value: here\n---\n\nA link to [Done](../{path}.md).\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["archive", "--workspace", str(workspace), "--json"])

    assert result.exit_code == exit_codes.GENERIC
    doc = json.loads(result.stdout)
    assert set(doc) == {"error"}
    error = doc["error"]
    assert error["command"] == "archive"
    assert error["reason"] == "refused"
    assert error["payload"]["refusals"]


def test_archive_json_conflict_carries_the_conflicting_paths(monkeypatch: pytest.MonkeyPatch, workspace: Path) -> None:
    plan = SimpleNamespace(
        path_mapping={"work/a": "work/_archive/a"}, warnings=(), refusals=(), move_plan=SimpleNamespace(stranded=())
    )
    wiki_plan = SimpleNamespace(
        tokens=(),
        skipped=(),
        moves=SimpleNamespace(moves=(), refusals=(), stranded=()),
    )
    run = SimpleNamespace(
        plan=plan,
        wiki_plan=wiki_plan,
        conflict=("log.md",),
        result=None,
        wiki=None,
        wiki_commit=None,
        pointer_cleared=False,
        pruned=None,
        prune_warnings=(),
        logged=None,
        ok=False,
    )
    monkeypatch.setattr(archive_module, "run_archive", lambda *_args, **_kwargs: run)

    result = runner.invoke(app, ["archive", "--workspace", str(workspace), "--json"])

    assert result.exit_code == exit_codes.GENERIC
    error = json.loads(result.stdout)["error"]
    assert error["reason"] == "conflict"
    assert error["payload"]["conflict"] == ["log.md"]


@pytest.mark.parametrize("failed_lane", ("work", "wiki"))
def test_archive_json_incomplete_apply_carries_an_error_envelope(
    monkeypatch: pytest.MonkeyPatch, workspace: Path, failed_lane: str
) -> None:
    """A successful plan must not turn either failed application into JSON success."""
    result = SimpleNamespace(
        ok=failed_lane != "work", written=(), warnings=(), rolled_back=False, failures=("disk",), commit=None
    )
    wiki = SimpleNamespace(
        ok=failed_lane != "wiki",
        archived=(),
        refusals=(),
        move=SimpleNamespace(failed=()),
        indexes=(),
    )
    run = SimpleNamespace(
        plan=SimpleNamespace(path_mapping={}, warnings=(), refusals=(), move_plan=SimpleNamespace(stranded=())),
        wiki_plan=SimpleNamespace(tokens=(), skipped=(), moves=SimpleNamespace(moves=(), refusals=(), stranded=())),
        conflict=(),
        result=result,
        wiki=wiki,
        wiki_commit=None,
        pointer_cleared=False,
        pruned=None,
        prune_warnings=(),
        logged=None,
        ok=True,
    )
    monkeypatch.setattr(archive_module, "run_archive", lambda *_args, **_kwargs: run)

    response = runner.invoke(app, ["archive", "--workspace", str(workspace), "--json"])

    assert response.exit_code == exit_codes.GENERIC
    document = json.loads(response.stdout)
    assert set(document) == {"error"}
    assert document["error"]["reason"] == "incomplete-apply"
    assert document["error"]["exit_code"] == exit_codes.GENERIC


def test_wiki_archive_json_refusal_carries_the_computed_refusals_in_the_envelope(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    refusal = SimpleNamespace(path="sources/one.md", kind="refused", detail="page changed")
    run = SimpleNamespace(
        plan=SimpleNamespace(path_mapping={}, warnings=(), refusals=(), move_plan=None),
        wiki_plan=SimpleNamespace(
            ok=False,
            tokens=("sources/one",),
            skipped=(),
            moves=SimpleNamespace(moves=(), refusals=(refusal,), stranded=()),
        ),
        conflict=(),
        result=None,
        wiki=None,
        wiki_commit=None,
        pointer_cleared=False,
        pruned=None,
        prune_warnings=(),
        logged=None,
        ok=False,
    )
    monkeypatch.setattr(maintenance, "run_archive", lambda *_args, **_kwargs: run, raising=False)

    result = runner.invoke(app, ["wiki", "archive", "sources/one", "--json", "--workspace", str(workspace)])

    assert result.exit_code == exit_codes.GENERIC
    error = json.loads(result.stdout)["error"]
    assert error["command"] == "wiki archive"
    assert error["reason"] == "refused"
    assert error["payload"]["wiki"]["refusals"]


def test_proposal_approve_json_unknown_target_carries_no_proposal_refusal(workspace: Path) -> None:
    result = runner.invoke(
        app, ["wiki", "proposal", "approve", "docs/explanations/nope.md", "--workspace", str(workspace), "--json"]
    )

    assert result.exit_code == exit_codes.GENERIC
    error = json.loads(result.stdout)["error"]
    assert error["command"] == "wiki proposal approve"
    assert error["reason"] == "refused"
    assert error["payload"]["refusals"][0]["kind"] == "no-proposal"


def test_proposal_approve_json_already_approved_carries_not_proposed_refusal(workspace: Path) -> None:
    filed = runner.invoke(
        app,
        [
            "wiki",
            "proposal",
            "file",
            "--type",
            "Explanation",
            "--title",
            "Typed CLI",
            "--id",
            "source-1",
            "--resource",
            "sources/one.md",
            "--workspace",
            str(workspace),
        ],
    )
    assert filed.exit_code == 0, filed.output
    command = ["wiki", "proposal", "approve", "docs/explanations/typed-cli.md", "--workspace", str(workspace), "--json"]
    assert runner.invoke(app, command).exit_code == 0
    result = runner.invoke(app, command)

    assert result.exit_code == exit_codes.GENERIC
    error = json.loads(result.stdout)["error"]
    assert error["reason"] == "refused"
    assert error["payload"]["refusals"][0]["kind"] == "not-proposed"


def test_proposal_file_json_unknown_type_has_a_usage_envelope(workspace: Path) -> None:
    result = runner.invoke(
        app,
        [
            "wiki",
            "proposal",
            "file",
            "--type",
            "nope",
            "--title",
            "Typed CLI",
            "--id",
            "source-1",
            "--resource",
            "sources/one.md",
            "--workspace",
            str(workspace),
            "--json",
        ],
    )

    assert result.exit_code == exit_codes.GENERIC
    error = json.loads(result.stdout)["error"]
    assert error["command"] == "wiki proposal file"
    assert error["reason"] == "usage"
    assert error["payload"] is None
