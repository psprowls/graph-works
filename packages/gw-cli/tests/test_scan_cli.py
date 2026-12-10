"""`gw scan` process-boundary modes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from code_wiki_okf.entities.sync import SyncSummary
from gw_cli import exit_codes
from gw_cli.cli import app
from gw_cli.wiki_cli import scan as scan_module
from gw_kernel.workspace.errors import ScanError, WorkspaceConfigError
from gw_wiki.scan.commands import ScanResult, StructuralSummary
from gw_wiki.scan.repo_scan import RepoScanRun
from gw_wiki.scan.scan_contract import ApplyResult, ScanWorklist, worklist_payload
from gw_wire.wiki import repo_scan_payload
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture
def initialized_workspace(tmp_path: Path) -> Path:
    """Create the smallest real initialized workspace for CLI boundary tests."""
    root = tmp_path / "works"
    result = runner.invoke(app, ["bootstrap", "--topic", "Demo", "--workspace", str(root)])
    assert result.exit_code == 0
    return root


@pytest.mark.parametrize(
    "args",
    (
        ("--emit-worklist", "--apply"),
        ("--emit-worklist", "--no-narrate"),
        ("--apply", "--no-narrate"),
    ),
)
def test_scan_rejects_conflicting_modes_before_workspace_resolution(args: tuple[str, ...]) -> None:
    """A mode-selection bug must not be able to choose an arbitrary branch."""
    result = runner.invoke(app, ["scan", *args])

    assert result.exit_code == 2
    assert "mutually exclusive" in result.stderr


@pytest.mark.parametrize(
    "args",
    (("--apply",), ("--apply", "--results-dir", "results"), ("--apply", "--short-head", "abc123")),
)
def test_apply_requires_both_process_handoff_inputs(args: tuple[str, ...]) -> None:
    """An incomplete handoff must be rejected rather than guessed."""
    result = runner.invoke(app, ["scan", *args])

    assert result.exit_code == 2
    assert "requires both --results-dir and --short-head" in result.stderr


@pytest.mark.parametrize(
    ("args", "message"),
    (
        (("--results-dir", "results"), "--results-dir is only valid with --apply"),
        (("--short-head", "abc123"), "--short-head is only valid with --apply"),
        (("--emit-worklist", "--results-dir", "results"), "--results-dir is only valid with --apply"),
        (("--emit-worklist", "--short-head", "abc123"), "--short-head is only valid with --apply"),
        (("--emit-worklist", "--json"), "--json is only valid in normal mode"),
        (
            ("--apply", "--results-dir", "results", "--short-head", "abc123", "--json"),
            "--json is only valid in normal mode",
        ),
    ),
)
def test_scan_rejects_mode_specific_inputs_outside_their_mode(args: tuple[str, ...], message: str) -> None:
    """Inert handoff flags must not silently change the normal scan path."""
    result = runner.invoke(app, ["scan", *args])

    assert result.exit_code == 2
    if "--json" in args:
        error = json.loads(result.stdout)["error"]
        assert (error["reason"], error["message"], result.stderr) == ("usage", message, "")
    else:
        assert message in result.stderr


@pytest.mark.parametrize(("no_narrate", "expected_narrate"), ((False, True), (True, False)))
def test_normal_scan_applies_and_translates_the_narration_flag(
    monkeypatch: pytest.MonkeyPatch,
    initialized_workspace: Path,
    no_narrate: bool,
    expected_narrate: bool,
) -> None:
    """A wrong `dry_run` or `narrate` argument would skip required scan work."""
    calls: list[dict[str, object]] = []

    async def fake_run_scan(*args: object, **kwargs: object) -> ScanResult:
        calls.append({"layout": args[0], "config": args[1], **kwargs})
        return ScanResult(structural=StructuralSummary(), worklist=ScanWorklist(short_head="abc123"))

    monkeypatch.setattr(scan_module, "run_scan", fake_run_scan)
    args = ["scan", "--json", "--workspace", str(initialized_workspace)]
    if no_narrate:
        args.append("--no-narrate")

    result = runner.invoke(app, args)

    assert result.exit_code == 0
    assert calls[0]["dry_run"] is False
    assert calls[0]["narrate"] is expected_narrate
    assert json.loads(result.stdout)["short_head"] == "abc123"


@pytest.mark.parametrize("no_narrate", (False, True))
@pytest.mark.parametrize("json_output", (False, True))
def test_normal_scan_exits_one_for_structural_catalog_declines_in_every_mode(
    monkeypatch: pytest.MonkeyPatch,
    initialized_workspace: Path,
    no_narrate: bool,
    json_output: bool,
) -> None:
    """Normal and structural-only CLI runs must reject the same catalog error."""

    async def fake_run_scan(*args: object, **kwargs: object) -> ScanResult:
        return ScanResult(
            structural=StructuralSummary(
                entities=SyncSummary(catalog_declined=(("packages/broken.md", "parse-error"),))
            ),
            worklist=ScanWorklist(short_head="abc123"),
            errors=("packages/broken.md: parse-error",),
        )

    monkeypatch.setattr(scan_module, "run_scan", fake_run_scan)
    args = ["scan", "--workspace", str(initialized_workspace)]
    if json_output:
        args.append("--json")
    if no_narrate:
        args.append("--no-narrate")

    result = runner.invoke(app, args)

    assert result.exit_code == exit_codes.GENERIC
    if json_output:
        assert json.loads(result.stdout)["entity_errors"] == ["packages/broken.md: parse-error"]
    else:
        assert result.stdout == ""
    assert result.stderr == ("" if json_output else "Error: scan completed with entity errors\n")


def test_normal_scan_exits_one_for_incomplete_entity_writes(
    monkeypatch: pytest.MonkeyPatch,
    initialized_workspace: Path,
) -> None:
    structural = StructuralSummary(
        entities=SyncSummary(skipped=("code-graph/demo/entities/packages/widgets.md: commit-error: disk full",))
    )

    async def fake_run_scan(*args: object, **kwargs: object) -> ScanResult:
        return ScanResult(
            structural=structural,
            worklist=ScanWorklist(short_head="abc123"),
            errors=structural.errors,
        )

    monkeypatch.setattr(scan_module, "run_scan", fake_run_scan)

    result = runner.invoke(app, ["scan", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert result.stderr == "Error: scan completed with entity errors\n"


def test_emit_writes_only_canonical_artifacts_and_resets_canonical_results(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """A wrong reset target could delete an external agent's unrelated files."""
    layout = scan_module.resolve_workspace(str(initialized_workspace))
    cache = scan_module.scan_cache_dir(layout)
    results = scan_module.scan_results_dir(layout)
    results.mkdir(parents=True)
    (results / "stale.json").write_text("old", encoding="utf-8")
    nested = results / "nested"
    nested.mkdir()
    (nested / "stale.json").write_text("old", encoding="utf-8")
    preserved = cache / "keep.txt"
    preserved.parent.mkdir(parents=True, exist_ok=True)
    preserved.write_text("keep", encoding="utf-8")
    calls: list[dict[str, object]] = []

    async def fake_build_worklist(*args: object, **kwargs: object) -> tuple[ScanWorklist, StructuralSummary]:
        calls.append({"layout": args[0], "config": args[1], **kwargs})
        return ScanWorklist(short_head="abc123"), StructuralSummary(entities=SyncSummary(written=("packages/demo",)))

    monkeypatch.setattr(scan_module, "build_scan_worklist", fake_build_worklist)

    result = runner.invoke(app, ["scan", "--emit-worklist", "--workspace", str(initialized_workspace)])

    assert result.exit_code == 0
    assert calls[0]["dry_run"] is False
    assert list(results.iterdir()) == []
    assert preserved.read_text(encoding="utf-8") == "keep"
    payload = json.loads(result.stdout)
    assert payload["worklist_path"] == str(cache / "worklist.json")
    assert payload["briefs_dir"] == str(cache / "briefs")
    assert payload["results_dir"] == str(results)


def test_emit_replaces_a_canonical_results_symlink_without_touching_its_target(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path, tmp_path: Path
) -> None:
    """A canonical leaf symlink must not turn reset into external deletion."""
    layout = scan_module.resolve_workspace(str(initialized_workspace))
    results = scan_module.scan_results_dir(layout)
    external = tmp_path / "external-results"
    external.mkdir()
    sentinel = external / "sentinel.json"
    sentinel.write_text("keep", encoding="utf-8")
    results.parent.mkdir(parents=True, exist_ok=True)
    results.symlink_to(external, target_is_directory=True)

    async def fake_build_worklist(*args: object, **kwargs: object) -> tuple[ScanWorklist, StructuralSummary]:
        return ScanWorklist(short_head="abc123"), StructuralSummary()

    monkeypatch.setattr(scan_module, "build_scan_worklist", fake_build_worklist)

    result = runner.invoke(app, ["scan", "--emit-worklist", "--workspace", str(initialized_workspace)])

    assert result.exit_code == 0
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert results.is_dir()
    assert not results.is_symlink()
    assert list(results.iterdir()) == []


def test_apply_refuses_a_stale_short_head_before_apply(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """A stale result directory must never be applied to a newer worklist."""
    layout = scan_module.resolve_workspace(str(initialized_workspace))
    worklist_path = scan_module.scan_cache_dir(layout) / scan_module.WORKLIST_FILENAME
    worklist_path.parent.mkdir(parents=True)
    worklist_path.write_text(json.dumps(worklist_payload(ScanWorklist(short_head="expected"))), encoding="utf-8")
    calls: list[object] = []
    monkeypatch.setattr(scan_module, "apply_scan_worklist", calls.append)
    monkeypatch.setattr(
        scan_module,
        "load_workspace_config",
        lambda _layout: (_ for _ in ()).throw(AssertionError("stale apply must not read bundle configuration")),
    )

    result = runner.invoke(
        app,
        [
            "scan",
            "--apply",
            "--results-dir",
            "results",
            "--short-head",
            "wrong",
            "--workspace",
            str(initialized_workspace),
        ],
    )

    assert result.exit_code == exit_codes.STALE
    assert calls == []
    assert "does not match" in result.stderr


def test_apply_maps_unsupported_worklist_schema_before_applying(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """A newer or older wire contract must fail closed instead of corrupting pages."""
    layout = scan_module.resolve_workspace(str(initialized_workspace))
    worklist_path = scan_module.scan_cache_dir(layout) / scan_module.WORKLIST_FILENAME
    worklist_path.parent.mkdir(parents=True)
    worklist_path.write_text('{"schema_version": 0}', encoding="utf-8")
    calls: list[object] = []
    monkeypatch.setattr(scan_module, "apply_scan_worklist", calls.append)

    result = runner.invoke(
        app,
        [
            "scan",
            "--apply",
            "--results-dir",
            "results",
            "--short-head",
            "abc123",
            "--workspace",
            str(initialized_workspace),
        ],
    )

    assert result.exit_code == exit_codes.SCHEMA_MISMATCH
    assert calls == []
    assert "unsupported worklist schema" in result.stderr


def test_apply_passes_the_validated_worklist_object_to_core(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """Replacing the cache file cannot swap the worklist after validation."""
    worklist = ScanWorklist(short_head="abc123")
    calls: list[dict[str, Any]] = []

    def fake_apply_scan_worklist(**kwargs: Any) -> ApplyResult:
        calls.append(kwargs)
        return ApplyResult()

    monkeypatch.setattr(scan_module, "load_worklist", lambda _path: worklist)
    monkeypatch.setattr(scan_module, "apply_scan_worklist", fake_apply_scan_worklist)

    result = runner.invoke(
        app,
        [
            "scan",
            "--apply",
            "--results-dir",
            "results",
            "--short-head",
            "abc123",
            "--workspace",
            str(initialized_workspace),
        ],
    )

    assert result.exit_code == 0
    assert calls[0]["worklist"] is worklist


def test_entity_errors_stay_in_apply_json_and_fail_the_command(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """A partial apply must remain machine-readable while returning failure."""
    layout = scan_module.resolve_workspace(str(initialized_workspace))
    worklist_path = scan_module.scan_cache_dir(layout) / scan_module.WORKLIST_FILENAME
    worklist_path.parent.mkdir(parents=True)
    worklist_path.write_text(json.dumps(worklist_payload(ScanWorklist(short_head="abc123"))), encoding="utf-8")
    calls: list[dict[str, Any]] = []

    def fake_apply_scan_worklist(**kwargs: Any) -> ApplyResult:
        calls.append(kwargs)
        return ApplyResult(entity_errors=("packages/demo: declined",))

    monkeypatch.setattr(scan_module, "apply_scan_worklist", fake_apply_scan_worklist)

    result = runner.invoke(
        app,
        [
            "scan",
            "--apply",
            "--results-dir",
            "results",
            "--short-head",
            "abc123",
            "--workspace",
            str(initialized_workspace),
        ],
    )

    assert result.exit_code == exit_codes.GENERIC
    assert calls[0]["dry_run"] is False
    assert json.loads(result.stdout) == {
        "narrated": 0,
        "sections_filled": 0,
        "stamped": 0,
        "entity_errors": ["packages/demo: declined"],
    }


def test_apply_reports_a_missing_worklist_instead_of_a_traceback(initialized_workspace: Path) -> None:
    """Applying before any emit is ordinary operator error and must read as a message."""
    result = runner.invoke(
        app,
        [
            "scan",
            "--apply",
            "--results-dir",
            "results",
            "--short-head",
            "abc123",
            "--workspace",
            str(initialized_workspace),
        ],
    )

    assert result.exit_code == exit_codes.GENERIC
    assert "Error: " in result.stderr


def test_apply_reports_a_failed_apply_instead_of_a_traceback(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """A mid-apply failure leaves pages half-written; it must surface, not raise."""
    layout = scan_module.resolve_workspace(str(initialized_workspace))
    worklist_path = scan_module.scan_cache_dir(layout) / scan_module.WORKLIST_FILENAME
    worklist_path.parent.mkdir(parents=True)
    worklist_path.write_text(json.dumps(worklist_payload(ScanWorklist(short_head="abc123"))), encoding="utf-8")

    def fail(**_kwargs: Any) -> ApplyResult:
        raise ScanError("results directory is incomplete")

    monkeypatch.setattr(scan_module, "apply_scan_worklist", fail)

    result = runner.invoke(
        app,
        [
            "scan",
            "--apply",
            "--results-dir",
            "results",
            "--short-head",
            "abc123",
            "--workspace",
            str(initialized_workspace),
        ],
    )

    assert result.exit_code == exit_codes.GENERIC
    assert "Error: results directory is incomplete" in result.stderr


def test_scan_reports_unreadable_configuration_before_running(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """Normal mode reads configuration first; its failure must not look like a scan failure."""

    def fail(_layout: object) -> object:
        raise WorkspaceConfigError("config.yaml is malformed")

    monkeypatch.setattr(scan_module, "load_workspace_config", fail)
    monkeypatch.setattr(
        scan_module, "run_scan", lambda *_args, **_kwargs: pytest.fail("an unreadable config must not start a scan")
    )

    result = runner.invoke(app, ["scan", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert "Error: config.yaml is malformed" in result.stderr


def test_emit_fails_when_the_catalog_declined_an_entity(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """A declined entity means the emitted worklist is incomplete; exiting zero would hide that."""

    async def fake_build_worklist(*_args: object, **_kwargs: object) -> tuple[ScanWorklist, StructuralSummary]:
        return ScanWorklist(short_head="abc123"), StructuralSummary(
            entities=SyncSummary(catalog_declined=(("packages/demo", "unadmitted"),))
        )

    monkeypatch.setattr(scan_module, "build_scan_worklist", fake_build_worklist)

    result = runner.invoke(app, ["scan", "--emit-worklist", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert "scan emitted entity errors" in result.stderr
    assert json.loads(result.stdout)["short_head"] == "abc123"


def test_emit_reports_incomplete_entity_writes_in_worklist_json(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """An omitted skipped-write failure would leave automation unable to repair the entity."""

    async def fake_build_worklist(*_args: object, **_kwargs: object) -> tuple[ScanWorklist, StructuralSummary]:
        return ScanWorklist(short_head="abc123"), StructuralSummary(
            entities=SyncSummary(
                skipped=("code-graph/demo/entities/packages/widgets.md: commit-error: disk full",),
                catalog_declined=(("packages/demo", "unadmitted"),),
            )
        )

    monkeypatch.setattr(scan_module, "build_scan_worklist", fake_build_worklist)

    result = runner.invoke(app, ["scan", "--emit-worklist", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert json.loads(result.stdout)["entity_errors"] == [
        "entity sync incomplete: code-graph/demo/entities/packages/widgets.md: commit-error: disk full",
        "packages/demo: unadmitted",
    ]


def test_scan_reports_a_failed_run_instead_of_a_traceback(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    """A scan that raises mid-walk must name the reason rather than crash the CLI."""

    async def fail(*_args: object, **_kwargs: object) -> ScanResult:
        raise ScanError("repository walk failed")

    monkeypatch.setattr(scan_module, "run_scan", fail)

    result = runner.invoke(app, ["scan", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert "Error: repository walk failed" in result.stderr


@pytest.mark.parametrize("mode", [[], ["--no-narrate"], ["--json"], ["--emit-worklist"]])
@pytest.mark.parametrize("has_error", [False, True])
def test_retention_warnings_are_visible_without_changing_exit_status(
    monkeypatch: pytest.MonkeyPatch,
    initialized_workspace: Path,
    mode: list[str],
    has_error: bool,
) -> None:
    warnings = ("old: retained entity: prose-edited", "old/index.md: retained index: authored")
    structural = StructuralSummary(
        warnings=warnings,
        entities=SyncSummary(catalog_declined=(("broken.md", "parse-error"),) if has_error else ()),
    )

    async def run(*args: object, **kwargs: object) -> ScanResult:
        return ScanResult(structural=structural, worklist=ScanWorklist(short_head="abc123"), errors=structural.errors)

    async def build(*args: object, **kwargs: object) -> tuple[ScanWorklist, StructuralSummary]:
        return ScanWorklist(short_head="abc123"), structural

    monkeypatch.setattr(scan_module, "run_scan", run)
    monkeypatch.setattr(scan_module, "build_scan_worklist", build)
    result = runner.invoke(app, ["scan", *mode, "--workspace", str(initialized_workspace)])
    assert result.exit_code == (1 if has_error else 0)
    if "--json" in mode or "--emit-worklist" in mode:
        assert json.loads(result.stdout)["warnings"] == list(warnings)
        assert "retained" not in result.stderr
    else:
        assert all(line.startswith("reconciled ") for line in result.stdout.splitlines())
        assert [line for line in result.stderr.splitlines() if line.startswith("Warning:")] == [
            f"Warning: {warning}" for warning in warnings
        ]


@pytest.mark.parametrize(
    "args",
    (
        ("--repo", "code"),
        ("--repo", "code", "--no-narrate", "--emit-worklist"),
        ("--repo", "code", "--no-narrate", "--apply"),
        ("--repo", "code", "--no-narrate", "--results-dir", "results"),
    ),
)
def test_repo_scan_is_structural_only_and_rejects_other_modes(args: tuple[str, ...]) -> None:
    """`--repo` must never reach the narrated or process-handoff paths."""
    result = runner.invoke(app, ["scan", *args])

    assert result.exit_code == 2
    assert "--repo runs a structural scan" in result.stderr


def test_dry_run_needs_repo() -> None:
    result = runner.invoke(app, ["scan", "--no-narrate", "--dry-run"])

    assert result.exit_code == 2
    assert "--dry-run is only supported with --repo" in result.stderr


@pytest.mark.parametrize("dry_run", (False, True))
def test_repo_scan_writes_by_default_and_plans_with_dry_run(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path, dry_run: bool
) -> None:
    calls: list[dict[str, object]] = []

    def fake_run_repo_scan(*args: object, **kwargs: object) -> RepoScanRun:
        calls.append(kwargs)
        return RepoScanRun("code", StructuralSummary(), None, None, applied=not dry_run)

    monkeypatch.setattr(scan_module, "run_repo_scan", fake_run_repo_scan)
    args = ["scan", "--repo", "code", "--no-narrate", "--json", "--workspace", str(initialized_workspace)]
    result = runner.invoke(app, [*args, "--dry-run"] if dry_run else args)

    assert result.exit_code == 0, result.output
    assert calls[0]["repo"] == "code" and calls[0]["dry_run"] is dry_run
    assert json.loads(result.stdout) == repo_scan_payload(
        RepoScanRun("code", StructuralSummary(), None, None, applied=not dry_run)
    )


def test_repo_scan_refusal_prints_the_payload_and_exits_one(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    refused = RepoScanRun("nope", StructuralSummary(), "unknown-repository", "'nope' is not a declared repository")
    monkeypatch.setattr(scan_module, "run_repo_scan", lambda *_a, **_k: refused)

    result = runner.invoke(
        app, ["scan", "--repo", "nope", "--no-narrate", "--json", "--workspace", str(initialized_workspace)]
    )

    assert result.exit_code == exit_codes.GENERIC
    assert json.loads(result.stdout)["refusal"] == "unknown-repository"
    assert result.stderr == ""


def test_repo_scan_incomplete_apply_exits_one(monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path) -> None:
    broken = StructuralSummary(entities=SyncSummary(skipped=("code-graph/code.md: commit-error: disk full",)))
    monkeypatch.setattr(
        scan_module, "run_repo_scan", lambda *_a, **_k: RepoScanRun("code", broken, None, None, applied=True)
    )

    result = runner.invoke(app, ["scan", "--repo", "code", "--no-narrate", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert result.stderr == "Error: scan --repo code: incomplete\n"


def test_repo_scan_plan_with_structural_errors_exits_one(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    broken = StructuralSummary(entities=SyncSummary(skipped=("code-graph/code.md: commit-error: disk full",)))
    monkeypatch.setattr(scan_module, "run_repo_scan", lambda *_a, **_k: RepoScanRun("code", broken, None, None))

    result = runner.invoke(
        app, ["scan", "--repo", "code", "--no-narrate", "--dry-run", "--workspace", str(initialized_workspace)]
    )

    assert result.exit_code == exit_codes.GENERIC
    assert result.stderr == "Error: scan --repo code: plan has structural errors\n"


# --- work-lane index reconciliation -------------------------------------------------------------


def _file_item(workspace: Path, title: str) -> str:
    result = runner.invoke(
        app,
        [
            "work",
            "file",
            "--title",
            title,
            "--kind",
            "Feature",
            "--summary",
            "One line",
            "--workspace",
            str(workspace),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    return str(json.loads(result.stdout)["path"])


def _outdated_index(workspace: Path) -> Path:
    """Reconcile once, then file an item so `work/index.md` exists but is behind the disk."""
    runner.invoke(app, ["work", "regen-index", "--workspace", str(workspace)])
    _file_item(workspace, "Alpha")
    return workspace / "okf" / "work" / "index.md"


def _index_codes(workspace: Path) -> list[str]:
    result = runner.invoke(app, ["work", "lint", "--workspace", str(workspace), "--json"])
    return [f["code"] for f in json.loads(result.stdout)["findings"] if f["code"].startswith("structure.index-")]


def _stub_structural_scan(monkeypatch: pytest.MonkeyPatch, *, errors: tuple[str, ...] = ()) -> None:
    async def fake_run_scan(*args: object, **kwargs: object) -> ScanResult:
        return ScanResult(structural=StructuralSummary(), worklist=ScanWorklist(short_head="abc123"), errors=errors)

    async def fake_build_worklist(*_a: object, **_k: object) -> tuple[ScanWorklist, StructuralSummary]:
        return ScanWorklist(short_head="abc123"), StructuralSummary()

    monkeypatch.setattr(scan_module, "run_scan", fake_run_scan)
    monkeypatch.setattr(scan_module, "build_scan_worklist", fake_build_worklist)


def test_scan_reconciles_outdated_work_index(monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path) -> None:
    _file_item(initialized_workspace, "Alpha")
    assert _index_codes(initialized_workspace)
    _stub_structural_scan(monkeypatch)

    result = runner.invoke(app, ["scan", "--no-narrate", "--json", "--workspace", str(initialized_workspace)])

    assert result.exit_code == 0, result.output
    indexes = json.loads(result.stdout)["work_indexes"]["indexes"]
    assert any(i.endswith("work/index.md") for i in indexes)
    assert _index_codes(initialized_workspace) == []


def test_emit_worklist_reconciles_work_index(monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path) -> None:
    _file_item(initialized_workspace, "Alpha")
    _stub_structural_scan(monkeypatch)

    result = runner.invoke(app, ["scan", "--emit-worklist", "--workspace", str(initialized_workspace)])

    assert result.exit_code == 0, result.output
    assert any(i.endswith("work/index.md") for i in json.loads(result.stdout)["work_indexes"]["indexes"])
    assert _index_codes(initialized_workspace) == []


def test_scan_with_reconciled_indexes_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path
) -> None:
    _file_item(initialized_workspace, "Alpha")
    runner.invoke(app, ["work", "regen-index", "--workspace", str(initialized_workspace)])
    index = initialized_workspace / "okf" / "work" / "index.md"
    before = index.read_bytes()
    _stub_structural_scan(monkeypatch)

    result = runner.invoke(app, ["scan", "--no-narrate", "--json", "--workspace", str(initialized_workspace)])

    assert result.exit_code == 0, result.output
    work_indexes = json.loads(result.stdout)["work_indexes"]
    assert work_indexes["indexes"] == []
    assert work_indexes["commit"] is None
    assert index.read_bytes() == before


def test_repo_scan_does_not_reconcile(monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path) -> None:
    index = _outdated_index(initialized_workspace)
    before = index.read_bytes()

    def fake_run_repo_scan(*args: object, **kwargs: object) -> RepoScanRun:
        return RepoScanRun("alpha", StructuralSummary(), None, None)

    monkeypatch.setattr(scan_module, "run_repo_scan", fake_run_repo_scan)

    result = runner.invoke(
        app, ["scan", "--repo", "alpha", "--no-narrate", "--json", "--workspace", str(initialized_workspace)]
    )

    assert result.exit_code == 0, result.output
    assert "work_indexes" not in json.loads(result.stdout)
    assert index.read_bytes() == before


@pytest.mark.parametrize("mode", [["--no-narrate", "--json"], ["--emit-worklist"]])
def test_failed_scan_does_not_reconcile(
    monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path, mode: list[str]
) -> None:
    index = _outdated_index(initialized_workspace)
    before = index.read_bytes()

    async def fake_run_scan(*args: object, **kwargs: object) -> ScanResult:
        return ScanResult(structural=StructuralSummary(), worklist=ScanWorklist(short_head="x"), errors=("boom",))

    async def fake_build_worklist(*_a: object, **_k: object) -> tuple[ScanWorklist, StructuralSummary]:
        return ScanWorklist(short_head="x"), StructuralSummary(entities=SyncSummary(catalog_declined=(("p", "r"),)))

    monkeypatch.setattr(scan_module, "run_scan", fake_run_scan)
    monkeypatch.setattr(scan_module, "build_scan_worklist", fake_build_worklist)

    result = runner.invoke(app, ["scan", *mode, "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert "work_indexes" not in result.stdout or '"work_indexes": null' in result.stdout
    assert index.read_bytes() == before


def test_reconcile_refusal_exits_nonzero(monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path) -> None:
    _stub_structural_scan(monkeypatch)
    monkeypatch.setattr(scan_module, "run_regen_indexes", lambda *a, **k: object())
    monkeypatch.setattr(
        scan_module,
        "regen_index_payload",
        lambda _r: {
            "indexes": [],
            "warnings": [],
            "refusals": [{"path": "work/a", "kind": "bad", "detail": "why"}],
            "applied": False,
            "rolled_back": False,
            "failures": [],
            "commit": None,
        },
    )

    result = runner.invoke(app, ["scan", "--no-narrate", "--json", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert result.stderr == ""
    assert json.loads(result.stdout)["work_indexes"]["refusals"]


def test_reconcile_incomplete_apply_exits_nonzero(monkeypatch: pytest.MonkeyPatch, initialized_workspace: Path) -> None:
    _stub_structural_scan(monkeypatch)
    monkeypatch.setattr(scan_module, "run_regen_indexes", lambda *a, **k: object())
    monkeypatch.setattr(
        scan_module,
        "regen_index_payload",
        lambda _r: {
            "indexes": ["i"],
            "warnings": [],
            "refusals": [],
            "applied": True,
            "rolled_back": True,
            "failures": ["f"],
            "commit": None,
        },
    )

    result = runner.invoke(app, ["scan", "--workspace", str(initialized_workspace)])

    assert result.exit_code == exit_codes.GENERIC
    assert "work index reconciliation incomplete" in result.stderr
