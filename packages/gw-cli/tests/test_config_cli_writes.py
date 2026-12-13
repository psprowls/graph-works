"""Validated config writes and projection refresh behavior."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from config_io import PlainYamlStore, RegistryError
from gw_cli import exit_codes
from gw_cli.config_cli import main as config_main
from gw_cli.config_cli.main import config_app
from typer.testing import CliRunner

runner = CliRunner()


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: 1\nworkflow_config: dispatch.yaml\n", encoding="utf-8")
    (root / "dispatch.yaml").write_text("pipeline: {rules: []}\n", encoding="utf-8")
    return root


def _load(path: Path) -> dict:
    return PlainYamlStore(path).read_explicit()


def test_set_writes_a_workflow_key_into_the_workflow_file(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    result = runner.invoke(
        config_app, ["set", "workflow.auto_drive.max_parallel", "3", "--workspace", str(root), "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert (payload["key"], payload["value"], payload["origin"]) == ("workflow.auto_drive.max_parallel", 3, "workflow")
    assert _load(root / "dispatch.yaml")["workflow"] == {"auto_drive": {"max_parallel": 3}}
    assert _load(root / "workspace.yaml") == {"version": 1, "workflow_config": "dispatch.yaml"}
    projection = json.loads((root / ".gw" / "cache" / "config.json").read_text(encoding="utf-8"))
    assert projection["workflow"] == {"auto_drive": {"max_parallel": 3}}


def test_set_preserves_the_authored_form_of_the_files_it_writes(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    workflow = (
        "# guide comment\n"
        "pipeline:\n"
        "  rules:\n"
        "    - match: {stage: finish}\n"
        "      prompt_tail: |-\n"
        "        a\n"
        "        b\n"
    )
    manifest = 'version: 1\nworkflow_config: dispatch.yaml\ntopic: "repro"\n'
    (root / "dispatch.yaml").write_text(workflow, encoding="utf-8")
    (root / "workspace.yaml").write_text(manifest, encoding="utf-8")

    runner.invoke(config_app, ["set", "workflow.auto_drive.max_parallel", "3", "--workspace", str(root)])
    runner.invoke(config_app, ["set", "topic", "other", "--workspace", str(root)])

    assert (root / "dispatch.yaml").read_text(
        encoding="utf-8"
    ) == workflow + "workflow:\n  auto_drive:\n    max_parallel: 3\n"
    assert (root / "workspace.yaml").read_text(encoding="utf-8") == manifest.replace('"repro"', '"other"')


def test_unset_removes_explicit_value_refreshes_projection_and_reports_default(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    runner.invoke(config_app, ["set", "workflow.auto_drive.max_parallel", "3", "--workspace", str(root)])

    result = runner.invoke(
        config_app, ["unset", "workflow.auto_drive.max_parallel", "--workspace", str(root), "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["value"] == 2
    assert payload["origin"] == "default"
    assert "auto_drive" not in (_load(root / "dispatch.yaml").get("workflow") or {})
    assert _load(root / "workspace.yaml") == {"version": 1, "workflow_config": "dispatch.yaml"}
    projection = json.loads((root / ".gw" / "cache" / "config.json").read_text(encoding="utf-8"))
    assert "max_parallel" not in projection.get("workflow", {}).get("auto_drive", {})


def test_set_local_writes_the_local_sibling_and_reports_shadowing(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    runner.invoke(config_app, ["set", "workflow.auto_drive.max_parallel", "4", "--workspace", str(root)])
    result = runner.invoke(
        config_app, ["set", "--local", "workflow.auto_drive.max_parallel", "2", "--workspace", str(root)]
    )
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "workflow.auto_drive.max_parallel = 2  (origin: workflow-local)",
        "  note: workflow file value 4 is shadowed by its .local sibling",
    ]
    assert _load(root / "dispatch.local.yaml") == {"workflow": {"auto_drive": {"max_parallel": 2}}}


def test_list_marks_workflow_origins(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    runner.invoke(config_app, ["set", "workflow.auto_drive.max_parallel", "4", "--workspace", str(root)])
    runner.invoke(config_app, ["set", "--local", "workflow.gate.max_concurrent", "1", "--workspace", str(root)])
    lines = runner.invoke(config_app, ["list", "--workspace", str(root)]).output.splitlines()
    assert "+ workflow.auto_drive.max_parallel = 4  [workflow; default 2]" in lines
    assert "~ workflow.gate.max_concurrent = 1  [workflow-local; default None]" in lines


def test_set_rejects_invalid_values_without_writing(tmp_path: Path) -> None:
    root = _workspace(tmp_path)

    result = runner.invoke(
        config_app,
        ["set", "workflow.auto_drive.max_parallel", "many", "--workspace", str(root)],
    )

    assert result.exit_code == exit_codes.GENERIC
    assert "expects an integer" in result.stderr
    assert _load(root / "workspace.yaml") == {"version": 1, "workflow_config": "dispatch.yaml"}
    assert not (root / ".gw" / "cache" / "config.json").exists()


def test_set_rejects_read_only_catalog_keys(tmp_path: Path) -> None:
    root = _workspace(tmp_path)

    result = runner.invoke(config_app, ["set", "version", "1", "--workspace", str(root)])

    assert result.exit_code == exit_codes.GENERIC
    assert "declared read-only" in result.stderr


def test_unset_unknown_key_uses_generic_exit(tmp_path: Path) -> None:
    root = _workspace(tmp_path)

    result = runner.invoke(config_app, ["unset", "does.not.exist", "--workspace", str(root)])

    assert result.exit_code == exit_codes.GENERIC
    assert result.stdout == ""
    assert "unknown config key 'does.not.exist'" in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["set", "topic", "Demo"],
        ["unset", "topic"],
        ["sync"],
    ],
)
def test_write_verbs_use_schema_mismatch_for_a_malformed_store(tmp_path: Path, arguments: list[str]) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: [unclosed\n", encoding="utf-8")

    result = runner.invoke(config_app, [*arguments, "--workspace", str(root)])

    assert result.exit_code == exit_codes.SCHEMA_MISMATCH
    assert result.stdout == ""
    assert "is not valid YAML" in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["set", "topic", "Demo"],
        ["unset", "topic"],
        ["sync"],
    ],
)
def test_write_verbs_preserve_not_initialized_for_a_missing_workspace(tmp_path: Path, arguments: list[str]) -> None:
    missing = tmp_path / "missing"

    result = runner.invoke(config_app, [*arguments, "--workspace", str(missing)])

    assert result.exit_code == exit_codes.NOT_INITIALIZED
    assert result.stdout == ""
    assert "no workspace.yaml here" in result.stderr


def test_sync_regenerates_projection_after_a_hand_edit(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    PlainYamlStore(root / "workspace.yaml").write(
        {"version": 1, "topic": "Hand edited", "workflow_config": "dispatch.yaml"}
    )

    result = runner.invoke(config_app, ["sync", "--workspace", str(root)])

    target = root / ".gw" / "cache" / "config.json"
    assert result.exit_code == 0
    assert result.stdout == f"[ok] projection: {target}\n"
    assert json.loads(target.read_text(encoding="utf-8"))["topic"] == "Hand edited"


def test_sync_json_names_the_projection_path(tmp_path: Path) -> None:
    root = _workspace(tmp_path)

    result = runner.invoke(config_app, ["sync", "--workspace", str(root), "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {"projection": str(root / ".gw" / "cache" / "config.json")}


def test_set_does_not_reorder_the_manifest(tmp_path: Path) -> None:
    # D-003: ruamel's safe representer sorts mapping keys by default, which
    # would turn a one-key write into a whole-file reordering diff. `version`
    # landing anywhere but first is the symptom.
    root = _workspace(tmp_path)
    manifest = root / "workspace.yaml"
    PlainYamlStore(manifest).write(
        {"version": 1, "topic": "t", "ignore": ["tmp/**"], "workflow_config": "dispatch.yaml"}
    )
    before = [
        line.split(":", 1)[0]
        for line in manifest.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith((" ", "-", "#"))
    ]

    result = runner.invoke(config_app, ["set", "topic", "Reordered?", "--workspace", str(root)])

    assert result.exit_code == 0
    after = [
        line.split(":", 1)[0]
        for line in manifest.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith((" ", "-", "#"))
    ]
    assert after == before
    assert after[0] == "version"


def test_sync_maps_a_registry_fault_to_the_generic_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A projection that cannot resolve the registry is a tool fault, not a malformed store."""
    root = _workspace(tmp_path)

    def raise_registry_error(*_args: object, **_kwargs: object) -> object:
        raise RegistryError("no projection resolver for 'workflow.*'")

    monkeypatch.setattr(config_main, "write_dispatch_projection", raise_registry_error)

    result = runner.invoke(config_app, ["sync", "--workspace", str(root)])

    assert result.exit_code == exit_codes.GENERIC
    assert result.stdout == ""
    assert "Error: no projection resolver for 'workflow.*'" in result.stderr


# --- the --local layer ------------------------------------------------------


def test_set_local_writes_only_the_local_file_and_projects_the_merged_view(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    shared_before = (root / "dispatch.yaml").read_bytes()
    manifest_before = (root / "workspace.yaml").read_bytes()

    result = runner.invoke(
        config_app,
        ["set", "--local", "workflow.auto_drive.max_parallel", "2", "--workspace", str(root), "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["value"] == 2
    assert payload["origin"] == "workflow-local"
    assert (root / "dispatch.yaml").read_bytes() == shared_before
    assert (root / "workspace.yaml").read_bytes() == manifest_before
    assert _load(root / "dispatch.local.yaml") == {"workflow": {"auto_drive": {"max_parallel": 2}}}
    projection = json.loads((root / ".gw" / "cache" / "config.json").read_text(encoding="utf-8"))
    assert projection["workflow"]["auto_drive"]["max_parallel"] == 2


def test_set_local_shadows_a_committed_value_without_touching_it(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    runner.invoke(config_app, ["set", "workflow.auto_drive.max_parallel", "4", "--workspace", str(root)])

    result = runner.invoke(
        config_app,
        ["set", "--local", "workflow.auto_drive.max_parallel", "2", "--workspace", str(root), "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert (payload["value"], payload["origin"], payload["shadowed"]) == (2, "workflow-local", 4)
    assert _load(root / "dispatch.yaml")["workflow"] == {"auto_drive": {"max_parallel": 4}}


def test_set_without_local_still_writes_only_the_committed_file(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    runner.invoke(config_app, ["set", "topic", "Committed", "--workspace", str(root)])
    assert not (root / "workspace.local.yaml").exists()
    assert PlainYamlStore(root / "workspace.yaml").read_explicit()["topic"] == "Committed"


def test_a_base_set_reports_the_true_effective_value_when_a_local_override_shadows_it(tmp_path: Path) -> None:
    # I-1: writing the base while a workspace.local.yaml override already
    # exists must not claim the write took effect on this machine — the
    # rendered origin/value have to match what `get` would show immediately
    # afterward.
    root = _workspace(tmp_path)
    runner.invoke(config_app, ["set", "--local", "topic", "Laptop", "--workspace", str(root)])

    result = runner.invoke(
        config_app,
        ["set", "topic", "Renamed", "--workspace", str(root), "--json"],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert (payload["value"], payload["origin"], payload["shadowed"]) == ("Laptop", "local", "Renamed")
    # The base write itself still happened — only the *reported* value changes.
    assert PlainYamlStore(root / "workspace.yaml").read_explicit()["topic"] == "Renamed"


def test_unset_local_removes_the_override_and_falls_back_to_the_base(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    runner.invoke(config_app, ["set", "workflow.auto_drive.max_parallel", "4", "--workspace", str(root)])
    runner.invoke(config_app, ["set", "--local", "workflow.auto_drive.max_parallel", "2", "--workspace", str(root)])

    result = runner.invoke(
        config_app,
        ["unset", "--local", "workflow.auto_drive.max_parallel", "--workspace", str(root), "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert (payload["value"], payload["origin"]) == (4, "workflow")
    assert not (_load(root / "dispatch.local.yaml").get("workflow") or {}).get("auto_drive")
    projection = json.loads((root / ".gw" / "cache" / "config.json").read_text(encoding="utf-8"))
    assert projection["workflow"]["auto_drive"]["max_parallel"] == 4


def test_a_failed_first_local_write_leaves_no_local_file_behind(tmp_path: Path) -> None:
    # "nope" fails int() coercion inside `coerce()`, before `set_key` ever
    # reads or writes the overlay's store — so no rollback fires at all; there
    # is simply nothing on disk yet for a refused first --local write to
    # create.
    root = _workspace(tmp_path)
    result = runner.invoke(
        config_app,
        ["set", "--local", "workflow.auto_drive.max_parallel", "nope", "--workspace", str(root)],
    )
    assert result.exit_code != 0
    assert not (root / "workspace.local.yaml").exists()
    assert not (root / "dispatch.local.yaml").exists()


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("document", [None, "pipeline: null\n", "pipeline: {rules: [{match: {}, agent: null}]}\n"])
def test_reference_write_validates_selected_pair_before_mutation(tmp_path, local, document):
    root = _workspace(tmp_path)
    target = root / ("workspace.local.yaml" if local else "workspace.yaml")
    before = target.read_bytes() if target.exists() else None
    if document is not None:
        (root / "other.yaml").write_text(document, encoding="utf-8", newline="")
    result = runner.invoke(
        config_app,
        ["set", "workflow_config", "other.yaml", "--workspace", str(root), *(["--local"] if local else [])],
    )
    assert result.exit_code == exit_codes.SCHEMA_MISMATCH
    assert (target.read_bytes() if target.exists() else None) == before
    assert not (root / ".gw/cache/config.json").exists()


def test_reference_write_validates_new_local_sibling_and_projects_provenance(tmp_path):
    root = _workspace(tmp_path)
    shared = root / "other.yml"
    shared.write_text("# shared\npipeline: {rules: []}\n", encoding="utf-8", newline="")
    sibling = root / "other.local.yml"
    sibling.write_text("pipeline: null\n", encoding="utf-8", newline="")
    args = ["set", "--local", "workflow_config", "other.yml", "--workspace", str(root)]
    result = runner.invoke(config_app, args)
    assert result.exit_code == exit_codes.SCHEMA_MISMATCH
    assert not (root / "workspace.local.yaml").exists()
    sibling.write_text("pipeline: {rules: []}\n", encoding="utf-8", newline="")
    before = shared.read_bytes()
    result = runner.invoke(config_app, args)
    assert result.exit_code == 0, result.output
    for verb in ["get", "list"]:
        result = runner.invoke(
            config_app,
            [verb, *(["workflow_config"] if verb == "get" else []), "--workspace", str(root), "--json"],
        )
        value = json.loads(result.stdout)
        row = value if verb == "get" else next(row for row in value["items"] if row["key"] == "workflow_config")
        assert (row["origin"], row["value"], row["shadowed"]) == ("local", "other.yml", "dispatch.yaml")
    payload = json.loads((root / ".gw/cache/config.json").read_bytes())
    assert payload["dispatch"]["shared_path"] == str(shared)
    assert payload["dispatch"]["local_path"] == str(sibling)
    assert shared.read_bytes() == before


def test_sync_refuses_invalid_rules_and_leaves_prior_projection_untouched(tmp_path):
    root = _workspace(tmp_path)
    assert runner.invoke(config_app, ["sync", "--workspace", str(root)]).exit_code == 0
    target = root / ".gw/cache/config.json"
    before = target.read_bytes()
    (root / "dispatch.yaml").write_text("pipeline: {rules: [{match: {}, mode: null}]}\n", encoding="utf-8", newline="")
    result = runner.invoke(config_app, ["sync", "--workspace", str(root)])
    assert result.exit_code == exit_codes.SCHEMA_MISMATCH
    assert target.read_bytes() == before


# -- the guidance settings: consent notices and the old scalar ---------------------

JUDGE = "workflow.guidance.judge"


def _set(root: Path, key: str, value: str, *extra: str):
    return runner.invoke(config_app, ["set", key, value, "--workspace", str(root), *extra])


def test_turning_the_judge_on_with_guidance_off_prints_both_notices_to_stderr(tmp_path: Path) -> None:
    from gw_kernel.workspace.guidance_setting import JUDGE_CONSENT, JUDGE_NO_EFFECT

    root = _workspace(tmp_path)
    result = _set(root, JUDGE, "true")
    assert result.exit_code == 0, result.output
    assert result.stdout == "workflow.guidance.judge = True  (origin: workflow)\n"
    assert result.stderr == f"{JUDGE_CONSENT}\n{JUDGE_NO_EFFECT}\n"


def test_turning_the_judge_on_with_guidance_on_prints_only_the_consent(tmp_path: Path) -> None:
    from gw_kernel.workspace.guidance_setting import JUDGE_CONSENT

    root = _workspace(tmp_path)
    _set(root, "workflow.guidance.enabled", "true")
    result = _set(root, JUDGE, "true", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["notices"] == [JUDGE_CONSENT]
    assert _load(root / "dispatch.yaml")["workflow"] == {"guidance": {"enabled": True, "judge": True}}


def test_json_carries_both_notices_and_text_none_for_the_judge_off(tmp_path: Path) -> None:
    from gw_kernel.workspace.guidance_setting import JUDGE_CONSENT, JUDGE_NO_EFFECT

    root = _workspace(tmp_path)
    assert json.loads(_set(root, JUDGE, "true", "--json").stdout)["notices"] == [JUDGE_CONSENT, JUDGE_NO_EFFECT]
    off = _set(root, JUDGE, "false")
    assert off.exit_code == 0 and off.stderr == ""
    assert json.loads(_set(root, JUDGE, "false", "--json").stdout)["notices"] == []


def test_every_other_key_has_an_empty_notices_array_and_no_stderr(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    text = _set(root, "workflow.auto_drive.max_parallel", "3")
    assert text.stderr == ""
    assert json.loads(_set(root, "workflow.guidance.enabled", "true", "--json").stdout)["notices"] == []


@pytest.mark.parametrize("local", [False, True])
def test_unset_removes_the_old_guidance_scalar(tmp_path: Path, local: bool) -> None:
    root = _workspace(tmp_path)
    target = root / ("dispatch.local.yaml" if local else "dispatch.yaml")
    original = target.read_text(encoding="utf-8") if target.exists() else ""
    target.write_text(original + "workflow:\n  guidance: 'on'\n", encoding="utf-8")
    refused = runner.invoke(config_app, ["get", "workflow.guidance.enabled", "--workspace", str(root)])
    assert refused.exit_code == exit_codes.SCHEMA_MISMATCH
    assert "workflow.guidance: on|off was replaced by workflow.guidance.enabled (true/false)" in refused.output
    listed = runner.invoke(config_app, ["list", "--workspace", str(root)])
    assert listed.exit_code == exit_codes.SCHEMA_MISMATCH and "was replaced by" in listed.output
    args = ["unset", "workflow.guidance", "--workspace", str(root), *(["--local"] if local else [])]
    result = runner.invoke(config_app, args)
    assert result.exit_code == 0, result.output
    assert "workflow" not in _load(target)
    after = runner.invoke(config_app, ["get", "workflow.guidance.enabled", "--workspace", str(root), "--json"])
    assert after.exit_code == 0 and json.loads(after.stdout)["value"] is False
