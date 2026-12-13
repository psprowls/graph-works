"""`gw config` — workspace-manifest configuration and host hook wiring."""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path

import typer
from config_io import RegistryError, StoreValidationError
from gw_kernel.hooks import Action, HooksSettingsError
from gw_kernel.hooks import apply as apply_hooks
from gw_kernel.workspace import manifest
from gw_kernel.workspace.discovery import find_repo_root
from gw_kernel.workspace.dispatch_config import is_retired_config_key, remove_retired_config_key
from gw_kernel.workspace.dispatch_projection import mutate_workspace_config, write_dispatch_projection
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.guidance_setting import OLD_GUIDANCE_KEY, remove_old_guidance_setting, set_notices
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.work_schemas import SchemaRefreshStale, apply_schema_refresh, plan_schema_refresh

from gw_cli import exit_codes
from gw_cli.config_cli.rendering import (
    show_hooks,
    show_projection,
    show_resolved,
    show_resolved_list,
    show_schema_refresh,
)
from gw_cli.errors import exit_error
from gw_cli.json_output import json_option
from gw_cli.workspace_resolution import resolve_workspace

config_app = typer.Typer(
    name="config",
    help="Read and write graph-works workspace configuration.",
    no_args_is_help=True,
)

_WORKSPACE_OPTION = typer.Option(
    "",
    "--workspace",
    help="Workspace path (default: GRAPH_WORKS_DIR, then cwd discovery).",
)
_JSON_OPTION = json_option("Emit machine-readable JSON.")
_SCHEMAS_OPTION = typer.Option(
    False, "--schemas", help="Preview refreshing installed work-lane schemas from the package."
)
_APPLY_OPTION = typer.Option(False, "--apply", help="With --schemas: apply the previewed refresh.")
_FORCE_OPTION = typer.Option(
    False, "--force", help="With --schemas: also replace edited or unrecorded copies (review the preview first)."
)
_REPO_OPTION = typer.Option(
    "",
    "--repo",
    help="Repository whose .claude/settings.local.json is written (default: cwd Git discovery).",
)
_HOOK_FEATURE_ARGUMENT = typer.Argument(..., help="transcript")
_LOCAL_OPTION = typer.Option(
    False,
    "--local",
    help=(
        "Write the machine-local layer: workspace.local.yaml, "
        "or the workflow file's .local sibling for workflow.* keys."
    ),
)


class HookFeature(StrEnum):
    """The closed hook-feature vocabulary exposed by core."""

    transcript = "transcript"


hooks_app = typer.Typer(
    name="hooks",
    help="Register or unregister opt-in hooks in .claude/settings.local.json.",
    no_args_is_help=True,
)
config_app.add_typer(hooks_app, name="hooks")


def _layout(workspace: str) -> WorkspaceLayout:
    return resolve_workspace(workspace)


def _repo_root(repo: str) -> Path:
    if repo:
        return Path(repo).expanduser().resolve()
    cwd = Path.cwd().resolve()
    return find_repo_root(cwd) or cwd


def _run_hooks(
    action: Action,
    feature: HookFeature,
    repo: str,
    *,
    json_output: bool,
) -> None:
    try:
        result = apply_hooks(action, feature.value, _repo_root(repo))
    except HooksSettingsError as exc:
        exit_error(str(exc), code=exit_codes.SCHEMA_MISMATCH, cause=exc)
    except WorkspaceError as exc:
        exit_error(str(exc), code=exit_codes.GENERIC, cause=exc)
    show_hooks(result, json_output=json_output)


@hooks_app.command()
def enable(
    feature: HookFeature = _HOOK_FEATURE_ARGUMENT,
    repo: str = _REPO_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Merge a feature's hook registrations into .claude/settings.local.json."""
    _run_hooks("enable", feature, repo, json_output=json_output)


@hooks_app.command()
def disable(
    feature: HookFeature = _HOOK_FEATURE_ARGUMENT,
    repo: str = _REPO_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Remove a feature's hook registrations from .claude/settings.local.json."""
    _run_hooks("disable", feature, repo, json_output=json_output)


@config_app.command(name="get")
def get_cmd(
    key: str = typer.Argument(..., help="Config key (see `gw config list`)."),
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Show a key's effective value and origin (env / local / manifest / workflow-local / workflow / default)."""
    try:
        result = manifest.resolve_checked_key(_layout(workspace), key, environ=os.environ)
    except RegistryError as exc:
        exit_error(str(exc), code=exit_codes.GENERIC, cause=exc)
    except (StoreValidationError, WorkspaceError) as exc:
        exit_error(str(exc), code=exit_codes.SCHEMA_MISMATCH, cause=exc)
    show_resolved(result, json_output=json_output)


@config_app.command(name="list")
def list_cmd(
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """List every resolved catalog key, including concrete wildcard keys."""
    try:
        results = manifest.resolve_checked_all(_layout(workspace), environ=os.environ)
    except RegistryError as exc:
        exit_error(str(exc), code=exit_codes.GENERIC, cause=exc)
    except (StoreValidationError, WorkspaceError) as exc:
        exit_error(str(exc), code=exit_codes.SCHEMA_MISMATCH, cause=exc)
    show_resolved_list(results, json_output=json_output)


@config_app.command(name="set")
def set_cmd(
    key: str = typer.Argument(...),
    value: str = typer.Argument(...),
    workspace: str = _WORKSPACE_OPTION,
    local: bool = _LOCAL_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Set a catalog key and refresh `.gw/cache/config.json`.

    Turning `workflow.guidance.judge` on prints the consent wording (and, while
    guidance is off, that the judge has no effect yet) to stderr, or as the
    `--json` payload's `notices` array, which is empty for every other key.
    """
    try:
        layout = _layout(workspace)
        mutate_workspace_config(layout, key, value, local=local)
        result = manifest.resolve_checked_key(layout, key, environ=os.environ)
        notices = set_notices(layout, key, result.value)
    except RegistryError as exc:
        exit_error(str(exc), code=exit_codes.GENERIC, cause=exc)
    except (StoreValidationError, WorkspaceError) as exc:
        exit_error(str(exc), code=exit_codes.SCHEMA_MISMATCH, cause=exc)
    show_resolved(result, json_output=json_output, notices=notices)


@config_app.command(name="unset")
def unset_cmd(
    key: str = typer.Argument(...),
    workspace: str = _WORKSPACE_OPTION,
    local: bool = _LOCAL_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Remove an explicit key, refresh the projection, and show its fallback."""
    try:
        layout = _layout(workspace)
        if key == OLD_GUIDANCE_KEY:
            result = remove_old_guidance_setting(layout, local=local)
        elif is_retired_config_key(key):
            result = remove_retired_config_key(layout, key, local=local)
        else:
            mutate_workspace_config(layout, key, None, local=local)
            result = manifest.resolve_checked_key(layout, key, environ=os.environ)
    except RegistryError as exc:
        exit_error(str(exc), code=exit_codes.GENERIC, cause=exc)
    except (StoreValidationError, WorkspaceError) as exc:
        exit_error(str(exc), code=exit_codes.SCHEMA_MISMATCH, cause=exc)
    show_resolved(result, json_output=json_output)


@config_app.command()
def sync(
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
    schemas: bool = _SCHEMAS_OPTION,
    apply: bool = _APPLY_OPTION,
    force: bool = _FORCE_OPTION,
) -> None:
    """Regenerate `.gw/cache/config.json` after an out-of-band manifest edit."""
    if (apply or force) and not schemas:
        raise typer.BadParameter("--apply and --force require --schemas")
    if schemas:
        _sync_schemas(workspace, apply=apply, force=force, json_output=json_output)
        return
    try:
        target = write_dispatch_projection(_layout(workspace))
    except RegistryError as exc:
        exit_error(str(exc), code=exit_codes.GENERIC, cause=exc)
    except (StoreValidationError, WorkspaceError) as exc:
        exit_error(str(exc), code=exit_codes.SCHEMA_MISMATCH, cause=exc)
    show_projection(target, json_output=json_output)


def _sync_schemas(workspace: str, *, apply: bool, force: bool, json_output: bool) -> None:
    layout = _layout(workspace)
    plan = plan_schema_refresh(layout, force=force)
    result = None
    if apply and plan.ok and plan.changed:
        try:
            result = apply_schema_refresh(plan)
        except SchemaRefreshStale as exc:
            exit_error(str(exc), code=exit_codes.STALE, cause=exc)
        except WorkspaceError as exc:
            exit_error(str(exc), code=exit_codes.SCHEMA_MISMATCH, cause=exc)
        except OSError as exc:
            exit_error("\n".join((str(exc), *getattr(exc, "__notes__", ()))), cause=exc)
    show_schema_refresh(plan, result, json_output=json_output)
    if not plan.ok:
        raise typer.Exit(exit_codes.SCHEMA_MISMATCH)
