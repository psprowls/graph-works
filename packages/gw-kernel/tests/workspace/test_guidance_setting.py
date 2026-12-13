"""`workflow.guidance.enabled` and `workflow.guidance.judge`, the refused old scalar, and the set notices."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_kernel.workspace import manifest
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.guidance_setting import (
    ENABLED_KEY,
    JUDGE_CONSENT,
    JUDGE_KEY,
    JUDGE_NO_EFFECT,
    OLD_GUIDANCE_ERROR,
    OLD_GUIDANCE_KEY,
    GuidanceSettings,
    guidance_enabled,
    guidance_settings,
    remove_old_guidance_setting,
    set_notices,
)
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.manifest import CATALOG, is_workflow_key
from gw_kernel.workspace.workflow_file import RETIRED_KEYS

ROLLOUT_WORDING = (
    "Sends this workspace's text to outside services. At plan and execute, `gw work next` sends the work "
    "item's title, description, tags, type and affects, its full design document, the file paths named in "
    "its plan (at execute), and the text and page title of every live claim and ADR decision about its "
    "repository. It goes to TypeSafe's Jev model through Vercel AI Gateway, billed to your "
    "`AI_GATEWAY_API_KEY`. Source files, ledger decisions and transcripts are not sent, but anything quoted "
    "in a design document is. Those companies' own terms govern what they keep."
)


def _init(tmp_path: Path) -> WorkspaceLayout:
    return apply_init(plan_init(tmp_path / "ws", today=date(2026, 11, 27), topic="Guidance")).layout


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="")


def _ws(tmp_path: Path, *, shared: str | None = None, local: str | None = None) -> WorkspaceLayout:
    """A workspace whose `workflow.guidance` block is *shared* / *local* (YAML flow text)."""
    layout = _init(tmp_path)
    if shared is not None:
        _write(layout.root / "workflow.yaml", f"pipeline: {{}}\nworkflow:\n  guidance: {shared}\n")
    if local is not None:
        _write(layout.root / "workflow.local.yaml", f"workflow:\n  guidance: {local}\n")
    return layout


def test_both_settings_default_false(tmp_path: Path) -> None:
    assert guidance_settings(_init(tmp_path)) == GuidanceSettings(enabled=False, judge=False)
    assert guidance_enabled(_init(tmp_path / "again")) is False


def test_shared_file_sets_both(tmp_path: Path) -> None:
    layout = _ws(tmp_path, shared="{enabled: true, judge: true}")
    assert guidance_settings(layout) == GuidanceSettings(enabled=True, judge=True)


def test_machine_local_override_wins(tmp_path: Path) -> None:
    layout = _ws(tmp_path, shared="{enabled: true, judge: true}", local="{judge: false}")
    assert guidance_settings(layout) == GuidanceSettings(enabled=True, judge=False)
    layout = _ws(tmp_path / "b", shared="{enabled: false}", local="{enabled: true}")
    assert guidance_enabled(layout) is True


def test_a_non_bool_value_is_refused(tmp_path: Path) -> None:
    layout = _ws(tmp_path, shared="{enabled: 'on'}")
    with pytest.raises(WorkspaceError, match=r"workflow\.guidance\.enabled: expects a boolean"):
        guidance_settings(layout)


@pytest.mark.parametrize("value", ["'on'", "'off'", "on", "maybe"])
def test_old_scalar_in_the_shared_file_is_refused(tmp_path: Path, value: str) -> None:
    layout = _ws(tmp_path, shared=value)
    with pytest.raises(WorkspaceError) as caught:
        guidance_settings(layout)
    assert str(caught.value) == f"{layout.root / 'workflow.yaml'}: {OLD_GUIDANCE_ERROR}"


def test_old_scalar_in_the_local_file_is_refused(tmp_path: Path) -> None:
    layout = _ws(tmp_path, local="'on'")
    with pytest.raises(WorkspaceError) as caught:
        guidance_settings(layout)
    assert str(caught.value) == f"{layout.root / 'workflow.local.yaml'}: {OLD_GUIDANCE_ERROR}"


def test_old_scalar_fails_get_and_list(tmp_path: Path) -> None:
    layout = _ws(tmp_path, shared="'off'")
    with pytest.raises(WorkspaceError, match=r"was replaced by workflow\.guidance\.enabled"):
        manifest.resolve_checked_key(layout, ENABLED_KEY, environ={})
    with pytest.raises(WorkspaceError, match=r"was replaced by workflow\.guidance\.enabled"):
        manifest.resolve_checked_all(layout, environ={})


def test_the_refusal_wording() -> None:
    assert OLD_GUIDANCE_ERROR == (
        "workflow.guidance: on|off was replaced by workflow.guidance.enabled (true/false); "
        "see also workflow.guidance.judge"
    )


def test_the_refusal_is_not_a_retired_key() -> None:
    assert OLD_GUIDANCE_KEY not in RETIRED_KEYS
    assert not any(ENABLED_KEY.startswith(retired) for retired in RETIRED_KEYS)


@pytest.mark.parametrize("local", [False, True])
def test_unset_removes_the_old_scalar(tmp_path: Path, local: bool) -> None:
    layout = _ws(tmp_path, **({"local": "'on'"} if local else {"shared": "'on'"}))
    resolved = remove_old_guidance_setting(layout, local=local)
    assert resolved.value is None
    assert guidance_settings(layout) == GuidanceSettings(enabled=False, judge=False)


def test_catalog_declares_both_bools() -> None:
    for key in (ENABLED_KEY, JUDGE_KEY):
        entry = next(entry for entry in CATALOG if entry.key == key)
        assert (entry.type, entry.default) == ("bool", False)
        assert is_workflow_key(key)
    assert not any(entry.key == OLD_GUIDANCE_KEY for entry in CATALOG)


def test_consent_wording_is_the_rollout_answer_and_the_judge_description() -> None:
    assert JUDGE_CONSENT == ROLLOUT_WORDING
    entry = next(entry for entry in CATALOG if entry.key == JUDGE_KEY)
    assert JUDGE_CONSENT in entry.description


def test_notices_for_the_judge_turned_on_with_guidance_off(tmp_path: Path) -> None:
    assert set_notices(_init(tmp_path), JUDGE_KEY, True) == (JUDGE_CONSENT, JUDGE_NO_EFFECT)


def test_notices_for_the_judge_turned_on_with_guidance_on(tmp_path: Path) -> None:
    layout = _ws(tmp_path, shared="{enabled: true}")
    assert set_notices(layout, JUDGE_KEY, True) == (JUDGE_CONSENT,)


def test_no_notices_for_the_judge_off_or_any_other_key(tmp_path: Path) -> None:
    layout = _init(tmp_path)
    assert set_notices(layout, JUDGE_KEY, False) == ()
    assert set_notices(layout, ENABLED_KEY, True) == ()
    assert set_notices(layout, "workflow.workspace_commits", "on") == ()


def test_the_conventions_page_carries_the_consent_wording_verbatim(tmp_path: Path) -> None:
    layout = _init(tmp_path)
    page = (layout.config_dir / "conventions" / "layout.md").read_text(encoding="utf-8")
    assert f"> {JUDGE_CONSENT}\n" in page
    assert "guidance: on|off` scalar is refused" in page
