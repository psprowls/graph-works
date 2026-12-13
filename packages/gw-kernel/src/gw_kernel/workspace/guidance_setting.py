"""The guidance settings: `workflow.guidance.enabled` and `workflow.guidance.judge`.

Both are bools, both `false` by default, both ordinary layered workflow-file
settings, so the machine-local file can override either. They replace the
`workflow.guidance: on|off` scalar with no compatibility reading: a workflow
file that still holds it is refused on every read (`workflow_file`, D-007),
and `remove_old_guidance_setting` is how `gw config unset workflow.guidance`
takes it out.

`set_notices` returns what `gw config set` prints after a key is set: the
consent wording when the judge is turned on, and a note when that has no
effect yet (D-008).
"""

from __future__ import annotations

from dataclasses import dataclass

from config_io import ConfigEntry, Resolved, StoreValidationError, resolve_key, unset_key

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.guidance_keys import (
    ENABLED_KEY,
    JUDGE_CONSENT,
    JUDGE_KEY,
    JUDGE_NO_EFFECT,
    OLD_GUIDANCE_ERROR,
    OLD_GUIDANCE_KEY,
)
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.manifest import checked_bool, dispatch_store, workspace_store
from gw_kernel.workspace.workflow_file import workflow_file_path


@dataclass(frozen=True, slots=True)
class GuidanceSettings:
    """Whether `gw work next` computes guidance, and whether plan and execute ask the judge."""

    enabled: bool
    judge: bool


def guidance_settings(layout: WorkspaceLayout) -> GuidanceSettings:
    """Both settings, each from its own winning layer.

    Raises:
        WorkspaceError: for a malformed value, or a workflow file still holding
            the old `workflow.guidance` scalar.
    """
    return GuidanceSettings(enabled=checked_bool(layout, ENABLED_KEY), judge=checked_bool(layout, JUDGE_KEY))


def guidance_enabled(layout: WorkspaceLayout) -> bool:
    """`workflow.guidance.enabled`."""
    return guidance_settings(layout).enabled


def set_notices(layout: WorkspaceLayout, key: str, value: object) -> tuple[str, ...]:
    """The notices for *key* just set to *value*: none for every key but the judge turned on.

    Turning the judge on gives the consent wording, and also the no-effect
    note when guidance is then off.
    """
    if key != JUDGE_KEY or value is not True:
        return ()
    if guidance_settings(layout).enabled:
        return (JUDGE_CONSENT,)
    return (JUDGE_CONSENT, JUDGE_NO_EFFECT)


def remove_old_guidance_setting(layout: WorkspaceLayout, *, local: bool = False) -> Resolved:
    """Remove the old `workflow.guidance` scalar from the shared (or, with *local*, the machine-local) workflow file.

    Reads the workflow file pair without validating it, because validation is
    what refuses the scalar. The temporary catalog is removal-only: it never
    admits the old key to a read or a write.
    """
    store = workspace_store(layout)
    try:
        base, overlay = store.read_base_explicit(), store.read_overlay_explicit()
    except StoreValidationError as exc:
        raise WorkspaceError(str(exc)) from exc
    shared = workflow_file_path(manifest_path=layout.manifest_path, base=base, overlay=overlay)
    pair = dispatch_store(shared)
    catalog = (ConfigEntry(key=OLD_GUIDANCE_KEY, type="str", default=None, description=OLD_GUIDANCE_ERROR),)
    unset_key(catalog, OLD_GUIDANCE_KEY, store=pair.overlay if local else pair.base)
    return resolve_key(catalog, OLD_GUIDANCE_KEY, store=pair, environ={})


__all__ = [
    "ENABLED_KEY",
    "JUDGE_CONSENT",
    "JUDGE_KEY",
    "JUDGE_NO_EFFECT",
    "OLD_GUIDANCE_ERROR",
    "OLD_GUIDANCE_KEY",
    "GuidanceSettings",
    "guidance_enabled",
    "guidance_settings",
    "remove_old_guidance_setting",
    "set_notices",
]
