"""The auto-drive plugin's launch recipe agrees with the backend's envelope and receipt rules."""

import json
import runpy
from dataclasses import replace

import pytest
from guard_paths import REPO
from subagents_io.backend import BackendError
from subagents_io.dispatch import PlannedDispatch, WorktreePlacement
from workflow_orca._launch import (
    LAUNCH_SPEC_PREFIX,
    check_launch_receipt,
    decode_launch_spec,
    encode_launch_spec,
)


@pytest.fixture
def dispatch():
    return PlannedDispatch(
        key="gw-execute-example",
        slug="work/feature-example",
        phase="execute",
        kind="Feature",
        effort="large",
        skill="superpowers:subagent-driven-development",
        mode="autonomous",
        agent="claude",
        model=None,
        reasoning_effort=None,
        worktree=WorktreePlacement("/tmp/example", "feature/example", None),
        merge_target="main",
        auto_merge=False,
        prompt="Perform the test task.",
    )


def receipt(agent="claude", model=None, effort=None):
    """Synthetic, mirroring runtime AM/jyn receipt constructors."""
    fields = {"agent": agent, "model": model, "effort": effort}
    return {"requested": dict(fields), "effective": dict(fields)}


@pytest.fixture
def plugin_recipe():
    return runpy.run_path(str(REPO / "plugins/gw/skills/auto-drive/references/launch-worker.py"))


@pytest.mark.parametrize(
    "agent,model,effort",
    [
        ("claude", None, None),
        ("codex", "provider model/é", "opaque-effort"),
    ],
)
def test_plugin_decodes_the_backend_envelope_exactly(dispatch, plugin_recipe, tmp_path, agent, model, effort):
    selected = replace(dispatch, agent=agent, model=model, reasoning_effort=effort, prompt="Prompt é\r\n\r\n")
    placement = ["--worktree", "path:/repo with spaces"]
    backend_spec = encode_launch_spec(selected, placement_argv=placement)
    request = decode_launch_spec(backend_spec)
    assert request["placement_argv"] == placement
    spec_path = tmp_path / "task.txt"
    spec_path.write_bytes(backend_spec.encode())
    plugin_request, prompt = plugin_recipe["decode_spec"](str(spec_path))
    assert plugin_request == request and prompt == selected.prompt


@pytest.mark.parametrize(
    "side,field", [(s, f) for s in ("requested", "effective") for f in ("agent", "model", "effort")]
)
@pytest.mark.parametrize("explicit", [False, True])
def test_plugin_and_backend_agree_on_effective_receipt_semantics(plugin_recipe, side, field, explicit):
    request = {
        "agent": "codex",
        "model": "opaque" if explicit else None,
        "reasoning_effort": "custom" if explicit else None,
    }
    proof = receipt(agent="codex", model="opaque", effort="custom")
    proof[side][field] = "different"
    reason = check_launch_receipt(request, proof)
    if field == "agent" or explicit:
        assert reason is not None
        with pytest.raises(SystemExit):
            plugin_recipe["check_receipt"](request, proof)
    else:
        assert reason is None
        plugin_recipe["check_receipt"](request, proof)


@pytest.mark.parametrize(
    "updates",
    [
        {"version": True},
        {"extra": "field"},
        {"dispatch_key": ""},
        {"model": None, "reasoning_effort": "high"},
        {"placement_argv": [3]},
    ],
)
def test_plugin_and_backend_reject_same_corrupt_envelopes(dispatch, plugin_recipe, tmp_path, updates):
    request = decode_launch_spec(encode_launch_spec(dispatch, placement_argv=[]))
    request.update(updates)
    spec = LAUNCH_SPEC_PREFIX + json.dumps(request) + "\nprompt"
    path = tmp_path / "task.txt"
    path.write_text(spec, encoding="utf-8")
    with pytest.raises(BackendError):
        decode_launch_spec(spec)
    with pytest.raises(SystemExit):
        plugin_recipe["decode_spec"](str(path))
