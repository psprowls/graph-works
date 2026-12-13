"""Starting an agent from a loadout: the steps `gw loadout launch` (and, later, `resume`) share.

Unlike `gw-claude`, whose rule is that any failure starts plain `claude`, a failure here is an error and
nothing starts: the user asked for a loadout. Finding the program and becoming it are `gw_cli.claude_launch`'s
(standard library only, shared with the wrapper).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import typer
from gw_kernel.workspace.launch_settings import launch_settings_path, write_launch_settings
from gw_kernel.workspace.launch_snapshots import read_launch_snapshot, unique_prefix
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadouts import (
    LaunchResolution,
    run_loadout_preview_launch,
    run_loadout_resolve_for_launch,
)
from gw_wire.loadout import loadout_launch_preview_payload, loadout_resolve_refusal_payload
from loadouts_io import Overrides, join_launch, render_launch

from gw_cli import claude_launch, exit_codes
from gw_cli.errors import exit_error
from gw_cli.loadout_cli import rendering

CODEX = "codex"


def require_terminal() -> None:
    """Refuse, before anything is written, when standard input or output is not a terminal."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        return
    exit_error(
        "the agent needs a terminal, and standard input or output is not one; "
        "use --worktree to open it in a new Orca terminal, or --dry-run to see the command"
    )


def resolve_for_launch(layout: WorkspaceLayout, name: str, overrides: Overrides) -> LaunchResolution:
    """Resolve the loadout and write its launch snapshot, or print its findings and stop with nothing written."""
    try:
        launch = run_loadout_resolve_for_launch(layout, name, overrides)
    except OSError as exc:
        exit_error(f"could not write the launch snapshot: {exc.strerror or exc}", reason="io")
    if launch.resolved is None or launch.material is None:
        typer.echo(rendering.launch_refusal_text(name, launch.findings), err=True)
        raise typer.Exit(code=exit_codes.GENERIC)
    return launch


def launch_from_snapshot(layout: WorkspaceLayout, name: str, content_hash: str) -> LaunchResolution:
    """The launch a snapshot holds, read strictly: a missing one is an error and nothing starts.

    There is no fallback to the loadout file, because the overrides the snapshot carries would be lost.
    """
    resolved = read_launch_snapshot(layout, content_hash)
    if resolved is None:
        exit_error(f"no launch snapshot {content_hash} in this workspace; nothing was started")
    if resolved.name != name:
        exit_error(f"launch snapshot {content_hash} is of loadout {resolved.name!r}, not {name!r}; nothing was started")
    return LaunchResolution(resolved, render_launch(resolved), resolved.findings, restored=True)


def require_snapshot_alone(overrides: Overrides, *, dry_run: bool, worktree: str | None, json_output: bool) -> None:
    """`--snapshot` already holds the overrides, and is what a new terminal runs: it takes nothing else."""
    given = (
        overrides.model is not None
        or overrides.effort is not None
        or overrides.initial_prompt is not None
        or dry_run
        or worktree is not None
        or json_output
    )
    if given:
        exit_error("--snapshot takes no override, --dry-run, --worktree or --json", code=2, reason="usage")


def require_program(name: str) -> str:
    """The first `name` on `PATH` that is not `gw-claude`, or one line on standard error and exit 127."""
    program = claude_launch.find_program(name)
    if program is None:
        exit_error(f"no `{name}` found on PATH", code=claude_launch.NO_CLAUDE_EXIT)
    return program


def private_settings_argument(layout: WorkspaceLayout, content_hash: str, settings: Mapping[str, object]) -> str | None:
    """Write the launch's private settings file and return its path; `None` (no file) for an empty object."""
    if not settings:
        return None
    try:
        return str(write_launch_settings(layout, content_hash, settings))
    except OSError as exc:
        exit_error(f"could not write the private settings file: {exc.strerror or exc}", reason="io")


def _start(
    layout: WorkspaceLayout,
    launch: LaunchResolution,
    program: str,
    *,
    name: str,
    announce_resume: bool,
    settings: bool,
    env: Mapping[str, str] | None = None,
) -> None:
    """Print every warning (and, for a launch, the resume command) and become the agent.

    Only whether a settings file is written and the `env` the agent gets differ between agents.
    """
    resolved, material = launch.resolved, launch.material
    assert resolved is not None
    assert material is not None
    settings_path = private_settings_argument(layout, resolved.content_hash, material.settings) if settings else None
    print_warnings(material.warnings)
    if announce_resume:
        print_resume_command(layout, resolved.content_hash)
    become(program, join_launch(material, settings_path), name=name, env=env)


def start_claude(layout: WorkspaceLayout, launch: LaunchResolution, program: str, *, announce_resume: bool) -> None:
    """Write the settings file, print every warning, and become `claude` with the loadout's arguments."""
    _start(layout, launch, program, name=claude_launch.CLAUDE, announce_resume=announce_resume, settings=True)


def start_codex(layout: WorkspaceLayout, launch: LaunchResolution, program: str, *, announce_resume: bool) -> None:
    """Print every warning and become `codex`, the loadout's `env` laid over the caller's environment.

    Codex has no settings file and takes no Claude flag, so none is written or passed.
    """
    assert launch.material is not None
    env = {**os.environ, **launch.material.env}
    _start(layout, launch, program, name=CODEX, announce_resume=announce_resume, settings=False, env=env)


#: The agents a loadout can start, each with the function that starts it.
_STARTERS: dict[str, Callable[..., None]] = {claude_launch.CLAUDE: start_claude, CODEX: start_codex}


def launchable_agent(launch: LaunchResolution) -> str:
    """The loadout's agent, `claude` or `codex`; any other is an error."""
    assert launch.resolved is not None
    agent = launch.resolved.agent
    if agent not in _STARTERS:
        exit_error(f"loadout {launch.resolved.name!r} is for {agent}; only claude and codex loadouts can be launched")
    return agent


def preview_launch(
    layout: WorkspaceLayout,
    name: str,
    overrides: Overrides,
    *,
    json_output: bool,
    folder: str | None = None,
) -> None:
    """Show what a launch would run (the verb's `--dry-run`) and change nothing: no snapshot, no settings file.

    `folder` is where a new terminal would open; the verbs that open one pass it, a launch here leaves it `None`.
    """
    launch = run_loadout_preview_launch(layout, name, overrides)
    refuse_unresolved(name, launch)
    preview_resolution(layout, launch, json_output=json_output, folder=folder)


def refuse_unresolved(name: str, launch: LaunchResolution) -> None:
    """Report the findings of a loadout that could not be resolved, as text or as a `--json` refusal; stop."""
    if launch.resolved is None or launch.material is None:
        message = rendering.launch_refusal_text(name, launch.findings)
        exit_error(message, payload=loadout_resolve_refusal_payload(launch.findings))


def preview_resolution(
    layout: WorkspaceLayout, launch: LaunchResolution, *, json_output: bool, folder: str | None = None
) -> None:
    """Show what starting `launch` would run (a resolved loadout and its material); change nothing."""
    assert launch.resolved is not None
    assert launch.material is not None
    agent = launchable_agent(launch)
    material = launch.material
    settings_path = str(launch_settings_path(layout, launch.resolved.content_hash)) if material.settings else None
    preview = loadout_launch_preview_payload(
        program=agent,
        args=join_launch(material, settings_path),
        settings=material.settings,
        env_names=sorted(material.env),
        warnings=material.warnings,
        snapshot_hash=launch.resolved.content_hash,
        folder=folder,
    )
    rendering.preview_report(preview, json_output=json_output)


def start_agent(layout: WorkspaceLayout, launch: LaunchResolution, *, announce_resume: bool = True) -> None:
    """Find the loadout's agent on `PATH` (before anything more is written) and start it.

    A launch (`announce_resume`) prints, after the warnings, the command that resumes the session it starts.
    """
    agent = launchable_agent(launch)
    program = require_program(agent)
    _STARTERS[agent](layout, launch, program, announce_resume=announce_resume)


def print_resume_command(layout: WorkspaceLayout, content_hash: str) -> None:
    """`gw loadout resume <start of the hash>` on standard error: at least 8 characters, one snapshot right now."""
    typer.echo(f"gw loadout resume {unique_prefix(layout, content_hash)}", err=True)


def print_warnings(warnings: Sequence[str]) -> None:
    """Every warning on standard error. Nothing waits for a key."""
    for warning in warnings:
        typer.echo(f"warning: {warning}", err=True)


def become(program: str, args: Sequence[str], *, name: str, env: Mapping[str, str] | None = None) -> None:
    """Replace this process with the agent (POSIX), or run it as a child and pass on its exit code."""
    try:
        code = claude_launch.start(program, args, name=name, env=env)
    except OSError as exc:
        exit_error(f"could not start {Path(program)}: {exc.strerror or exc}", code=claude_launch.NOT_STARTED_EXIT)
    raise typer.Exit(code=code)
