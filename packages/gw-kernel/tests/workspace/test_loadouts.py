"""`run_loadout_list`: the kernel supplies `<workspace root>/loadouts/` and loadouts-io reads it."""

from __future__ import annotations

from pathlib import Path

from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.loadouts import run_loadout_list, run_loadout_show
from loadouts_io import Overrides


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def test_lists_the_loadouts_beneath_the_workspace_root(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "reviewer.md", "---\nagent: claude\nlabel: Reviewer\n---\n")

    listing = run_loadout_list(layout)

    assert [(item.name, item.agent, item.label) for item in listing.loadouts] == [("reviewer", "claude", "Reviewer")]


def test_does_not_read_the_config_or_bundle_folders(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(layout.config_dir / "loadouts" / "elsewhere.md", "---\nagent: claude\n---\n")
    _write(layout.bundle_dir / "loadouts" / "elsewhere.md", "---\nagent: claude\n---\n")

    assert run_loadout_list(layout).loadouts == ()


def test_show_resolves_a_workspace_loadout_with_overrides_and_writes_nothing(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "reviewer.md", "---\nagent: claude\nmodel: opus\n---\n")
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))

    result = run_loadout_show(layout, "reviewer", Overrides(model="haiku"))

    assert result.resolved is not None
    assert result.resolved.values["model"] == "haiku"
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before
    assert not run_loadout_show(layout, "absent").ok


def test_show_carries_the_rendering_warnings_and_none_when_it_cannot_resolve(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(
        tmp_path / "loadouts" / "clash.md",
        "---\nagent: claude\noutput_style: terse\nsettings:\n  outputStyle: verbose\n---\n",
    )

    shown = run_loadout_show(layout, "clash")

    assert shown.rendering_warnings == (
        "settings key outputStyle is set by the overlay and by a loadout field; the field wins",
    )
    assert shown.resolution.resolved is shown.resolved
    assert run_loadout_show(layout, "absent").rendering_warnings == ()


def test_a_workspace_with_no_loadouts_folder_lists_nothing(tmp_path: Path) -> None:
    listing = run_loadout_list(layout_for(tmp_path))

    assert listing.loadouts == ()
    assert listing.findings == ()


def test_validate_returns_every_finding_and_writes_nothing(tmp_path: Path) -> None:
    from gw_kernel.workspace.loadouts import run_loadout_validate

    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "bad.md", "---\nagent: nope\n---\n")
    _write(tmp_path / "loadouts" / "Skip Me.md", "---\nagent: claude\n---\n")
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))

    findings = run_loadout_validate(layout)

    assert sorted((f.severity, f.file.name) for f in findings) == [("error", "bad.md"), ("warning", "Skip Me.md")]
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before
