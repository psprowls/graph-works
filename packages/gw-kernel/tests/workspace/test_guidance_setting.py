"""`workflow.guidance`: whether `gw work next` assembles guidance (default off)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.guidance_setting import GUIDANCE_KEY, GUIDANCE_MODES, guidance_enabled
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.manifest import CATALOG, is_workflow_key


def _init(tmp_path: Path) -> WorkspaceLayout:
    return apply_init(plan_init(tmp_path / "ws", today=date(2026, 11, 27), topic="Guidance")).layout


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="")


def _ws(tmp_path: Path, *, shared: str | None = None, local: str | None = None) -> WorkspaceLayout:
    layout = _init(tmp_path)
    if shared is not None:
        _write(layout.root / "workflow.yaml", f"pipeline: {{}}\nworkflow:\n  guidance: {shared}\n")
    if local is not None:
        _write(layout.root / "workflow.local.yaml", f"workflow:\n  guidance: {local}\n")
    return layout


def test_guidance_defaults_off(tmp_path: Path) -> None:
    assert guidance_enabled(_init(tmp_path)) is False


def test_guidance_on(tmp_path: Path) -> None:
    assert guidance_enabled(_ws(tmp_path, shared="'on'")) is True


def test_guidance_explicit_off(tmp_path: Path) -> None:
    assert guidance_enabled(_ws(tmp_path, shared="'off'")) is False


def test_local_overlay_turns_guidance_on(tmp_path: Path) -> None:
    assert guidance_enabled(_ws(tmp_path, shared="'off'", local="'on'")) is True


def test_invalid_guidance_value_is_a_workspace_error(tmp_path: Path) -> None:
    layout = _ws(tmp_path, shared="maybe")
    with pytest.raises(WorkspaceError, match=r"workflow\.guidance: expects one of on, off, got 'maybe'"):
        guidance_enabled(layout)


def test_catalog_declares_guidance() -> None:
    entry = next(entry for entry in CATALOG if entry.key == GUIDANCE_KEY)
    assert (entry.type, entry.default) == ("str", "off")
    assert is_workflow_key(GUIDANCE_KEY)
    assert GUIDANCE_MODES == ("on", "off")
