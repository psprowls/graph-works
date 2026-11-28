"""`workflow.guidance`: whether `gw work next` assembles guidance.

Off by default. Only an invalid value raises -- a configuration error naming
the file it came from.
"""

from __future__ import annotations

from typing import Literal

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.manifest import resolve_checked_key, value_source

GuidanceMode = Literal["on", "off"]
GUIDANCE_MODES: tuple[GuidanceMode, ...] = ("on", "off")
GUIDANCE_KEY = "workflow.guidance"


def guidance_enabled(layout: WorkspaceLayout) -> bool:
    """`workflow.guidance`, validated against its enum: true only for `on`."""
    resolved = resolve_checked_key(layout, GUIDANCE_KEY, environ={})
    value = resolved.value
    if value not in GUIDANCE_MODES:
        expected = ", ".join(GUIDANCE_MODES)
        raise WorkspaceError(
            f"{value_source(layout, resolved)}: {GUIDANCE_KEY}: expects one of {expected}, got {value!r}"
        )
    return value == "on"


__all__ = [
    "GUIDANCE_KEY",
    "GUIDANCE_MODES",
    "GuidanceMode",
    "guidance_enabled",
]
