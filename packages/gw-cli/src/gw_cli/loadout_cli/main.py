"""`gw loadout` — read the workspace's loadouts, and start an agent from one (`launch`).

Every verb but `launch` is read-only. ADR 2026-08-13-command-modules: each verb resolves the workspace,
calls the kernel adapter (`gw_kernel.workspace.loadouts`), and prints; `loadouts-io` owns the logic and gw-wire the
JSON projection. One function per verb, each with its own rendering function in
`rendering.py`, so verbs are added by appending.
"""

from __future__ import annotations

import typer
from gw_kernel.workspace.loadouts import Overrides, run_loadout_list, run_loadout_show, run_loadout_validate

from gw_cli import exit_codes
from gw_cli.errors import exit_error
from gw_cli.json_output import json_option
from gw_cli.loadout_cli import launching, orca_tab, rendering, resuming
from gw_cli.workspace_resolution import resolve_workspace

loadout_app = typer.Typer(
    name="loadout",
    help="Agent launch profiles (loadouts) kept in this workspace's loadouts folder.",
    no_args_is_help=True,
)

_WORKSPACE_OPTION = typer.Option(
    "", "--workspace", help="Workspace path (default: GRAPH_WORKS_DIR, then cwd discovery)."
)
_JSON_OPTION = json_option("Emit machine-readable JSON.")


@loadout_app.command("list")
def list_loadouts(
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """List every loadout: name, label, description, agent, layer and findings."""
    listing = run_loadout_list(resolve_workspace(workspace))
    rendering.list_report(listing, json_output=json_output)


@loadout_app.command("show")
def show_loadout(
    name: str = typer.Argument(..., help="Loadout name."),
    model: str | None = typer.Option(None, "--model", help="Override the loadout's model."),
    effort: str | None = typer.Option(None, "--effort", help="Override the loadout's effort."),
    initial_prompt: str | None = typer.Option(
        None, "--prompt", help="Replace the loadout's initial prompt; an empty value means no prompt."
    ),
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Show a loadout's resolved values, the source of each one and its findings."""
    shown = run_loadout_show(
        resolve_workspace(workspace),
        name,
        Overrides(model=model, effort=effort, initial_prompt=initial_prompt),
    )
    rendering.show_report(shown, json_output=json_output)
    if not shown.ok:
        raise typer.Exit(code=exit_codes.GENERIC)


def _require_launch_flags(*, focus: bool, json_output: bool, dry_run: bool, worktree: str | None, verb: str) -> None:
    """The flag pairings `launch` and `resume` share: `--focus` needs `--worktree`, `--json` needs a printing mode."""
    if focus and worktree is None:
        exit_error("--focus needs --worktree: it switches to the new Orca terminal", code=2, reason="usage")
    if json_output and not (dry_run or worktree is not None):
        exit_error(
            f"--json needs --dry-run or --worktree: the agent owns the output of a real {verb}",
            code=2,
            reason="usage",
        )


@loadout_app.command("launch")
def launch_loadout(
    name: str = typer.Argument(..., help="Loadout name."),
    model: str | None = typer.Option(None, "--model", help="Override the loadout's model for this launch."),
    effort: str | None = typer.Option(None, "--effort", help="Override the loadout's effort for this launch."),
    initial_prompt: str | None = typer.Option(
        None, "--prompt", help="Replace the loadout's initial prompt; an empty value starts with no prompt."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show the program, arguments, settings and warnings of the launch; change nothing."
    ),
    worktree: str | None = typer.Option(
        None,
        "--worktree",
        help="Open the session in a new Orca terminal in this existing folder (`.` for here); creates no worktree.",
    ),
    focus: bool = typer.Option(False, "--focus", help="With --worktree: switch to the new terminal."),
    snapshot: str | None = typer.Option(
        None, "--snapshot", hidden=True, help="Start from this launch snapshot (what a --worktree terminal runs)."
    ),
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Start the loadout's agent (Claude or Codex) in this terminal and folder with everything the loadout sets.

    Any problem is an error and nothing starts. Needs a terminal, except with --dry-run, which shows what would
    run (every environment value as <set>) and writes and starts nothing, and with --worktree, which opens the
    session in a new Orca terminal (in the background unless --focus) and prints its handle.
    """
    _require_launch_flags(focus=focus, json_output=json_output, dry_run=dry_run, worktree=worktree, verb="launch")
    overrides = Overrides(model=model, effort=effort, initial_prompt=initial_prompt)
    if snapshot is not None:
        launching.require_snapshot_alone(overrides, dry_run=dry_run, worktree=worktree, json_output=json_output)
        launching.require_terminal()
        layout = resolve_workspace(workspace)
        launching.start_agent(layout, launching.launch_from_snapshot(layout, name, snapshot))
        return
    folder = None if worktree is None else orca_tab.existing_folder(worktree)
    if dry_run:
        launching.preview_launch(
            resolve_workspace(workspace),
            name,
            overrides,
            json_output=json_output,
            folder=None if folder is None else str(folder),
        )
        return
    if folder is not None:
        orca_tab.require_orca()
        layout = resolve_workspace(workspace)
        launch = launching.resolve_for_launch(layout, name, overrides)
        orca_tab.open_launch_tab(layout, launch, folder, focus=focus, json_output=json_output)
        return
    launching.require_terminal()
    layout = resolve_workspace(workspace)
    launch = launching.resolve_for_launch(layout, name, overrides)
    launching.start_agent(layout, launch)


@loadout_app.command("resume")
def resume_loadout(
    target: str = typer.Argument(..., help="Loadout name, or a launch snapshot's hash (at least 8 characters)."),
    conversation: str | None = typer.Argument(
        None, help="Conversation to reopen; without one the agent's own picker opens."
    ),
    initial_prompt: str | None = typer.Option(
        None, "--prompt", help="Send this as the next message; needs a conversation."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show the program, arguments, settings and warnings of the resume; change nothing."
    ),
    worktree: str | None = typer.Option(
        None,
        "--worktree",
        help="Reopen it in a new Orca terminal in this existing folder (`.` for here); creates no worktree.",
    ),
    focus: bool = typer.Option(False, "--focus", help="With --worktree: switch to the new terminal."),
    prompt_file: str | None = typer.Option(
        None, "--prompt-file", hidden=True, help="Read the next message from this file, once (what a tab runs)."
    ),
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Reopen a past conversation with the plugins, settings, model and effort it was launched with.

    A loadout name means its latest launch, whoever made it; a hash (or its start) means that launch exactly, even
    after the loadout file changed. The loadout's own initial prompt is never sent. Needs a terminal, except with
    --dry-run, which writes and starts nothing, and with --worktree, which reopens the conversation in a new Orca
    terminal (in the background unless --focus) on that exact snapshot and prints its handle.
    """
    _require_launch_flags(focus=focus, json_output=json_output, dry_run=dry_run, worktree=worktree, verb="resume")
    if conversation is not None and conversation.startswith("-"):
        exit_error(
            f"a conversation cannot start with '-': the agent would read {conversation!r} as an option",
            code=2,
            reason="usage",
        )
    if initial_prompt is not None and conversation is None:
        exit_error(
            "--prompt needs a conversation: the agent would read text given without one as a search term",
            code=2,
            reason="usage",
        )
    if prompt_file is not None:
        resuming.require_prompt_file_alone(
            conversation,
            given=initial_prompt is not None or dry_run or worktree is not None or focus or json_output,
        )
    folder = None if worktree is None else orca_tab.existing_folder(worktree)
    if dry_run:
        layout = resolve_workspace(workspace)
        resolved, warnings = resuming.select_snapshot(layout, target, write=False)
        launch = resuming.resume_launch(resolved, conversation, initial_prompt, warnings)
        shown_folder = None if folder is None else str(folder)
        launching.preview_resolution(layout, launch, json_output=json_output, folder=shown_folder)
        return
    if folder is not None:
        orca_tab.require_orca()
        layout = resolve_workspace(workspace)
        resolved, warnings = resuming.select_snapshot(layout, target, write=True)
        launch = resuming.resume_launch(resolved, conversation, initial_prompt, warnings)
        orca_tab.open_resume_tab(
            layout, launch, conversation, initial_prompt, folder, focus=focus, json_output=json_output
        )
        return
    launching.require_terminal()
    layout = resolve_workspace(workspace)
    if prompt_file is not None:
        initial_prompt = resuming.take_prompt(layout, prompt_file)
    resolved, warnings = resuming.select_snapshot(layout, target, write=True)
    launch = resuming.resume_launch(resolved, conversation, initial_prompt, warnings)
    launching.start_agent(layout, launch, announce_resume=False)


@loadout_app.command("validate")
def validate(
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Check every loadout in both layers; exit non-zero when any finding is an error."""
    findings = run_loadout_validate(resolve_workspace(workspace))
    rendering.validate_report(findings, json_output=json_output)
    if any(finding.is_error for finding in findings):
        raise typer.Exit(code=exit_codes.GENERIC)
