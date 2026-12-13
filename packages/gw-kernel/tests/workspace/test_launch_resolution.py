"""Resolve for launch: resolve or restore, write the snapshot, render, and the missing-snapshot warning."""

from __future__ import annotations

from pathlib import Path

from gw_kernel.workspace.launch_snapshots import snapshots_dir
from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.loadouts import run_loadout_preview_launch, run_loadout_resolve_for_launch
from loadouts_io import Overrides


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _snapshot_files(tmp_path: Path) -> list[str]:
    folder = snapshots_dir(layout_for(tmp_path))
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


def test_without_a_hash_it_resolves_writes_the_snapshot_and_renders(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "reviewer.md", "---\nagent: claude\nmodel: opus\n---\n")

    result = run_loadout_resolve_for_launch(layout, "reviewer", Overrides(effort="high", initial_prompt="go"))

    assert result.ok
    assert not result.restored
    assert result.material is not None
    assert result.material.args == ("--model", "opus", "--effort", "high", "go")
    assert result.snapshot_hash is not None
    assert _snapshot_files(tmp_path) == [f"{result.snapshot_hash}.json"]


def test_a_preview_gives_the_launch_resolution_and_writes_nothing(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "reviewer.md", "---\nagent: claude\nmodel: opus\n---\n")
    before = sorted(tmp_path.rglob("*"))

    preview = run_loadout_preview_launch(layout, "reviewer", Overrides(effort="high", initial_prompt="go"))
    real = run_loadout_resolve_for_launch(layout, "reviewer", Overrides(effort="high", initial_prompt="go"))

    assert preview.material == real.material
    assert preview.snapshot_hash == real.snapshot_hash
    assert sorted(tmp_path.rglob("*")) != before  # the real launch wrote; the preview alone did not
    other = tmp_path / "other"
    _write(other / "loadouts" / "reviewer.md", "---\nagent: claude\n---\n")
    before = sorted(other.rglob("*"))
    run_loadout_preview_launch(layout_for(other), "reviewer")
    assert sorted(other.rglob("*")) == before


def test_a_preview_of_a_loadout_that_cannot_resolve_has_findings_and_no_material(tmp_path: Path) -> None:
    result = run_loadout_preview_launch(layout_for(tmp_path), "nope")
    assert not result.ok
    assert result.material is None
    assert result.findings


def test_a_hash_with_a_snapshot_renders_from_it_without_reading_the_loadout_file(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    file = tmp_path / "loadouts" / "reviewer.md"
    _write(file, "---\nagent: claude\nmodel: opus\n---\n")
    first = run_loadout_resolve_for_launch(layout, "reviewer")
    assert first.snapshot_hash is not None

    _write(file, "---\nagent: codex\nmodel: other\n---\n")
    again = run_loadout_resolve_for_launch(layout, "reviewer", None, first.snapshot_hash)
    file.unlink()
    gone = run_loadout_resolve_for_launch(layout, "reviewer", None, first.snapshot_hash)

    assert again.restored and gone.restored
    assert again.resolved == first.resolved == gone.resolved
    assert again.material == first.material == gone.material
    assert _snapshot_files(tmp_path) == [f"{first.snapshot_hash}.json"]


def test_a_hash_without_a_snapshot_resolves_again_with_a_warning_and_the_new_hash(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "reviewer.md", "---\nagent: claude\nmodel: opus\n---\n")
    missing = "a" * 64

    result = run_loadout_resolve_for_launch(layout, "reviewer", None, missing)

    assert result.ok and not result.restored
    assert result.snapshot_hash != missing
    assert result.material is not None
    assert len(result.material.warnings) == 1
    assert missing in result.material.warnings[0]
    assert _snapshot_files(tmp_path) == [f"{result.snapshot_hash}.json"]


def test_a_malformed_hash_is_treated_as_a_missing_snapshot(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "reviewer.md", "---\nagent: claude\n---\n")

    result = run_loadout_resolve_for_launch(layout, "reviewer", None, "../../x")

    assert result.ok
    assert result.material is not None
    assert len(result.material.warnings) == 1


def test_an_unknown_or_broken_loadout_carries_findings_and_writes_nothing(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _write(tmp_path / "loadouts" / "bad.md", "---\nagent: nope\n---\n")

    for name in ("bad", "absent"):
        result = run_loadout_resolve_for_launch(layout, name, None, "b" * 64)
        assert not result.ok
        assert result.material is None
        assert result.snapshot_hash is None
        assert any(finding.is_error for finding in result.findings)

    assert not snapshots_dir(layout).exists()
