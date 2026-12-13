"""What a dispatched worker gets of a loadout, decided in one place."""

from __future__ import annotations

from pathlib import Path

from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.loadout_dispatch import decide_loadout_dispatch, workspace_reaches
from gw_kernel.workspace.loadouts import run_loadout_show
from loadouts_io import ResolvedLoadout

FULL_CLAUDE = (
    "---\nagent: claude\nmodel: opus\neffort: high\nplugins: [a@b]\ndisable_plugins: [c@d]\n"
    "disable_skills: [skill-x]\noutput_style: terse\ncontext_scripts: [./ctx.sh]\n"
    "env:\n  TOKEN: s3cr3t-value\nsettings:\n  foo: 1\ninitial_prompt: hello\npermission_mode: plan\n---\n"
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _resolved(root: Path, text: str, name: str = "x") -> ResolvedLoadout:
    _write(root / "loadouts" / f"{name}.md", text)
    resolved = run_loadout_show(layout_for(root), name).resolved
    assert resolved is not None
    return resolved


def test_claude_in_a_reachable_worktree_gets_everything_but_permission_mode(tmp_path: Path) -> None:
    decision = decide_loadout_dispatch(_resolved(tmp_path, FULL_CLAUDE), placed=True, reachable=True)

    assert decision.note is True
    assert decision.dropped == ("permission_mode",)
    assert decision.warnings == (
        "loadout 'x': permission_mode is set but Orca decides it for a dispatched worker; it is dropped",
    )
    assert (decision.name, len(decision.content_hash)) == ("x", 64)
    assert decision.agent == "claude"


def test_a_loadout_without_permission_mode_or_initial_prompt_warns_of_nothing(tmp_path: Path) -> None:
    resolved = _resolved(tmp_path, "---\nagent: claude\nmodel: opus\ninitial_prompt: hi\n---\n")

    decision = decide_loadout_dispatch(resolved, placed=True, reachable=True)

    assert (decision.dropped, decision.warnings, decision.note) == ((), (), True)


def test_codex_keeps_only_model_and_effort_and_env_is_named_never_valued(tmp_path: Path) -> None:
    text = (
        "---\nagent: codex\nmodel: gpt\neffort: low\nenv:\n  TOKEN: s3cr3t-value\n"
        "initial_prompt: hi\nsettings:\n  a: 1\n---\n"
    )

    decision = decide_loadout_dispatch(_resolved(tmp_path, text), placed=True, reachable=True)

    assert decision.note is False
    assert decision.dropped == ("env", "settings")
    assert len(decision.warnings) == 2
    assert all("Codex" in w for w in decision.warnings)
    assert "s3cr3t-value" not in "".join(decision.warnings)


def test_unplaced_claude_drops_every_wrapper_part_and_writes_no_note(tmp_path: Path) -> None:
    decision = decide_loadout_dispatch(_resolved(tmp_path, FULL_CLAUDE), placed=False, reachable=True)

    assert decision.note is False
    assert decision.dropped == (
        "plugins",
        "disable_plugins",
        "disable_skills",
        "output_style",
        "context_scripts",
        "env",
        "settings",
        "permission_mode",
    )
    assert all("workspace root" in w for w in decision.warnings[:-1])
    assert "s3cr3t-value" not in "".join(decision.warnings)


def test_unreachable_worktree_drops_like_the_root_with_its_own_reason(tmp_path: Path) -> None:
    decision = decide_loadout_dispatch(_resolved(tmp_path, FULL_CLAUDE), placed=True, reachable=False)

    assert decision.note is False
    assert "env" in decision.dropped
    assert all("workspace.yaml" in w for w in decision.warnings if "permission_mode" not in w)


def test_model_and_effort_are_never_dropped(tmp_path: Path) -> None:
    resolved = _resolved(tmp_path, "---\nagent: claude\nmodel: opus\neffort: high\n---\n")

    decision = decide_loadout_dispatch(resolved, placed=False, reachable=False)

    assert (decision.dropped, decision.warnings) == ((), ())


def test_rendering_warnings_of_the_loadout_are_included_for_claude(tmp_path: Path) -> None:
    text = "---\nagent: claude\noutput_style: terse\nsettings:\n  outputStyle: verbose\n---\n"

    decision = decide_loadout_dispatch(_resolved(tmp_path, text), placed=True, reachable=True)

    assert decision.warnings == (
        "settings key outputStyle is set by the overlay and by a loadout field; the field wins",
    )


def test_workspace_reaches_walks_up_to_the_nearest_manifest(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    _write(root / "workspace.yaml", "version: 1\n")
    layout = layout_for(root)
    inside = root / ".gw" / "worktrees" / "r" / "b"
    inside.mkdir(parents=True)
    outside = tmp_path / "elsewhere" / "wt"
    outside.mkdir(parents=True)
    nested = root / "sub" / "wt"
    _write(root / "sub" / "workspace.yaml", "version: 1\n")
    nested.mkdir(parents=True)

    assert workspace_reaches(layout, inside) is True
    assert workspace_reaches(layout, root / ".gw" / "worktrees" / "r" / "not-yet-made") is True
    assert workspace_reaches(layout, outside) is False
    assert workspace_reaches(layout, nested) is False
    assert workspace_reaches(layout, root) is True
