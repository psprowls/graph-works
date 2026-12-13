"""`gw work next --file`: auto / path / skip, text summary, exit code unaffected, guidance off, and the judge."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import Result
from gw_cli.cli import app
from gw_pipeline.guidance import assembly, render
from gw_work.commands import OFF_WARNING
from typer.testing import CliRunner

runner = CliRunner()
ITEM = "work/feature-g"


DESIGN = f"{ITEM}/references/01-design.md"


def _seed(workspace: Path, *, ledger: bool = True, guidance: bool = True, phase: str = "design") -> Path:
    if guidance:
        workflow = workspace / "workflow.yaml"
        workflow.write_text(
            "workflow:\n  guidance: {enabled: true}\n" + workflow.read_text(encoding="utf-8"),
            encoding="utf-8",
            newline="\n",
        )
    bundle = workspace / "okf"
    page = bundle / f"{ITEM}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: Feature\ntitle: G\ndescription: d\nstatus: stable\nwork_status: open\nphase: {phase}\n"
        "effort: medium\nopened: 2026-09-01\nupdated: 2026-09-01\nrepo: r\n"
        f"sources:\n- id: design\n  resource: /{DESIGN}\naffects:\n- packages/a\n---\n\n## Plan\n",
        encoding="utf-8",
        newline="\n",
    )
    design = bundle / DESIGN
    design.parent.mkdir(parents=True, exist_ok=True)
    design.write_text("The walker parses tokens from source files.\n", encoding="utf-8", newline="\n")
    if ledger:
        path = bundle / ITEM / "references" / "00-decisions.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "# Decisions\n\n## D-001 — Which?\nstatus: answered\n\n**Answer:** This.\n", encoding="utf-8", newline="\n"
        )
    return bundle / ITEM / "references" / f"guidance-{phase}.md"


def _run(workspace: Path, *extra: str) -> Result:
    return runner.invoke(app, ["work", "next", ITEM, "--workspace", str(workspace), *extra])


def test_default_auto_writes_and_reports_the_file(workspace: Path) -> None:
    target = _seed(workspace)
    result = _run(workspace, "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["guidance_file"] == str(target) and target.exists()
    assert [e["id"] for e in payload["guidance"]] == ["D-001"]
    assert payload["guidance"][0]["kind"] == "ledger"


def test_empty_file_skips_the_write(workspace: Path) -> None:
    target = _seed(workspace)
    payload = json.loads(_run(workspace, "--json", "--file", "").stdout)
    assert payload["guidance_file"] is None and len(payload["guidance"]) == 1
    assert not target.exists()


def test_explicit_path(workspace: Path, tmp_path: Path) -> None:
    _seed(workspace)
    out = tmp_path / "g.md"
    payload = json.loads(_run(workspace, "--json", "--file", str(out)).stdout)
    assert payload["guidance_file"] == str(out) and out.exists()


def test_a_relative_path_is_reported_absolute(workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(workspace)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    payload = json.loads(_run(workspace, "--json", "--file", "out/g.md").stdout)
    expected = (cwd / "out" / "g.md").resolve()
    assert payload["guidance_file"] == str(expected) and expected.exists()


def test_text_mode_prints_one_summary_line(workspace: Path) -> None:
    target = _seed(workspace)
    result = _run(workspace)
    assert result.exit_code == 0
    assert "guidance: 1 ledger decision, " in result.stdout and f"→ {target}" in result.stdout


def test_text_mode_none(workspace: Path) -> None:
    _seed(workspace, ledger=False)
    result = _run(workspace, "--file", "")
    assert "guidance: none" in result.stdout


def test_the_next_alias_takes_file_too(workspace: Path) -> None:
    _seed(workspace)
    result = runner.invoke(app, ["next", ITEM, "--workspace", str(workspace), "--json", "--file", ""])
    assert result.exit_code == 0 and json.loads(result.stdout)["guidance_file"] is None


def test_guidance_warnings_never_change_the_exit_code(workspace: Path) -> None:
    _seed(workspace, phase="plan")
    (workspace / "okf" / DESIGN).unlink()  # a registered design that cannot be read -> nothing to match
    result = _run(workspace, "--json")
    payload = json.loads(result.stdout)
    assert payload["guidance_warnings"] and result.exit_code == 0


def test_a_claim_matching_the_design_is_selected_at_plan(workspace: Path) -> None:
    target = _seed(workspace, ledger=False, phase="plan")
    claims = workspace / "okf" / "explanations" / "walker.md"
    claims.parent.mkdir(parents=True, exist_ok=True)
    claims.write_text(
        "---\ntype: Explanation\ntitle: Overview\nstatus: stable\nclaims:\n"
        "  - id: C1\n    claim: The walker parses tokens.\n    about: [pkg:o/r/a]\n"
        "  - id: C2\n    claim: Unrelated cheese.\n    about: [pkg:o/r/a]\n---\n\n# Overview\n",
        encoding="utf-8",
        newline="\n",
    )
    result = _run(workspace, "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["guidance_warnings"] == []
    assert [(e["kind"], e["id"], e["why"], e["score"]) for e in payload["guidance"]] == [
        ("claim", "C1", "text match", None)
    ]
    assert payload["guidance_judged"] is False
    assert payload["guidance_file"] == str(target)
    packet = target.read_text(encoding="utf-8")
    assert packet.startswith(f"# Guidance packet: plan: {ITEM}\n\n## Selected claims and decisions\n\n")
    assert packet.endswith(
        f"{render.NOT_JUDGED_SENTENCE}\n\n- The walker parses tokens. ([Overview](/explanations/walker.md), C1)\n"
    )


def _walker_claims(workspace: Path) -> None:
    claims = workspace / "okf" / "explanations" / "walker.md"
    claims.parent.mkdir(parents=True, exist_ok=True)
    claims.write_text(
        "---\ntype: Explanation\ntitle: Overview\nstatus: stable\nclaims:\n"
        "  - id: C1\n    claim: The walker parses tokens.\n    about: [pkg:o/r/a]\n"
        "  - id: C2\n    claim: Unrelated cheese.\n    about: [pkg:o/r/a]\n---\n\n# Overview\n",
        encoding="utf-8",
        newline="\n",
    )


def _judge_on(workspace: Path) -> None:
    workflow = workspace / "workflow.yaml"
    text = workflow.read_text(encoding="utf-8").replace("{enabled: true}", "{enabled: true, judge: true}")
    workflow.write_text(text, encoding="utf-8", newline="\n")


def test_a_judged_plan_end_to_end(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _seed(workspace, ledger=False, phase="plan")
    _walker_claims(workspace)
    _judge_on(workspace)
    keys: list[str] = []

    def fake_post(body: dict[str, object], api_key: str, timeout: float) -> object:
        keys.append(api_key)
        questions = body["questions"]
        assert isinstance(questions, dict)
        scores = {key: 0.92 if "cheese" in str(q) else 0.3 for key, q in questions.items()}
        return {"answers": {key: {"type": "noul", "noul": value} for key, value in scores.items()}}

    monkeypatch.setattr("gw_pipeline.guidance.judge.post", fake_post)
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "the-key")
    result = _run(workspace, "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert keys == ["the-key"]
    assert payload["guidance_warnings"] == []
    assert [(e["id"], e["why"], e["score"]) for e in payload["guidance"]] == [("C2", "judged", 0.92)]
    assert payload["guidance_judged"] is True
    packet = target.read_text(encoding="utf-8")
    assert f"{render.JUDGED_SENTENCE}\n\n- Unrelated cheese. ([Overview](/explanations/walker.md), C2)\n" in packet
    text = _run(workspace, "--refresh-guidance")
    assert "guidance: 1 selected (judged), " in text.stdout


def test_a_judge_with_no_key_warns_and_sends_the_offline_pick(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(workspace, ledger=False, phase="plan")
    _walker_claims(workspace)
    _judge_on(workspace)
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    result = _run(workspace, "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["guidance_warnings"] == [assembly.JUDGE_SKIPPED_WARNING]
    assert [(e["id"], e["why"], e["score"]) for e in payload["guidance"]] == [("C1", "text match", None)]
    assert payload["guidance_judged"] is False


def test_a_tokenizer_failure_sends_guidance_with_null_counts(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _seed(workspace)
    baseline = _run(workspace, "--json", "--file", "")
    assert baseline.exit_code == 0, baseline.output

    def no_tokenizer(text: str) -> int:
        raise OSError("ProxyError")

    monkeypatch.setattr(assembly, "count_tokens", no_tokenizer)
    result = _run(workspace, "--json")
    assert result.exit_code == baseline.exit_code, result.output
    payload = json.loads(result.stdout)
    assert [(e["id"], e["tokens"]) for e in payload["guidance"]] == [("D-001", None)]
    assert payload["guidance_file"] == str(target) and target.exists()
    assert payload["guidance_warnings"] == [assembly.TOKENS_UNAVAILABLE_WARNING.format(cause="ProxyError")]
    assert payload["action"] == json.loads(baseline.stdout)["action"]


def test_the_text_line_leaves_out_an_unknown_token_figure(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _seed(workspace)

    def no_tokenizer(text: str) -> int:
        raise OSError("ProxyError")

    monkeypatch.setattr(assembly, "count_tokens", no_tokenizer)
    result = _run(workspace)
    assert result.exit_code == 0, result.output
    assert f"guidance: 1 ledger decision → {target}" in result.stdout
    assert "tokens →" not in result.stdout


def test_off_by_default_json(workspace: Path) -> None:
    target = _seed(workspace, guidance=False)
    result = _run(workspace, "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["guidance"] == []
    assert payload["guidance_warnings"] == ["guidance off (workflow.guidance.enabled)"]
    assert "guidance_judged" in payload and payload["guidance_judged"] is None
    assert payload["guidance_warnings"] == [OFF_WARNING]
    assert payload["guidance_file"] is None
    assert not target.exists()


def test_off_ignores_file_flag(workspace: Path, tmp_path: Path) -> None:
    _seed(workspace, guidance=False)
    out = tmp_path / "x.md"
    result = _run(workspace, "--file", str(out), "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["guidance_file"] is None
    assert not out.exists()


def test_text_mode_reports_guidance_off(workspace: Path) -> None:
    _seed(workspace, guidance=False)
    result = _run(workspace)
    assert result.exit_code == 0, result.output
    assert "guidance: none" in result.stdout
    assert OFF_WARNING in result.stderr
