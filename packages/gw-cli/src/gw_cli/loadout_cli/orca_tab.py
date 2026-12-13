"""Opening an agent in a new Orca terminal: the steps `launch --worktree` and `resume --worktree` share.

gw resolves the loadout and writes its launch snapshot first; the tab then runs a short `gw loadout ...` command that
names the workspace and the snapshot's full hash and nothing else: no prompt and no `env` value ever appears in it.
`workflow_orca` is imported only when a tab is opened, so `gw loadout --help` stays light.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from gw_kernel.workspace.launch_prompts import write_prompt_handoff
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadouts import LaunchResolution
from gw_wire.loadout import loadout_tab_payload
from loadouts_io import ResolvedLoadout

from gw_cli.errors import exit_error
from gw_cli.json_output import emit
from gw_cli.loadout_cli import launching

if TYPE_CHECKING:
    from workflow_orca import OrcaCliError

NOT_INSTALLED = "Orca is not installed: no `orca` found on PATH"
NOT_RUNNING = "Orca is not running; start it and try again"
FOLDER_UNKNOWN = "Orca does not know the folder {folder}; add it to Orca as a repository or worktree first"


def existing_folder(path: str) -> Path:
    """The absolute path of an existing folder (`.` included), or a refusal. Nothing is created."""
    folder = Path(path).expanduser()
    if not folder.exists():
        exit_error(f"--worktree {path!r} does not exist; it must be an existing folder (gw never creates one)")
    if not folder.is_dir():
        exit_error(f"--worktree {path!r} is not a folder; it must be an existing folder")
    return folder.resolve()


def require_orca() -> None:
    """Refuse, before anything is written, when there is no `orca` on `PATH`."""
    if shutil.which("orca") is None:
        exit_error(NOT_INSTALLED)


def tab_command(args: Sequence[str]) -> str:
    """The text Orca types into the tab's shell for `args`, quoted for that shell."""
    return subprocess.list2cmdline(list(args)) if os.name == "nt" else shlex.join(args)


def snapshot_launch_command(layout: WorkspaceLayout, resolved: ResolvedLoadout) -> str:
    """`gw loadout launch <name> --snapshot <full hash> --workspace <root>`: starts from the snapshot, nothing else."""
    return tab_command(
        ["gw", "loadout", "launch", resolved.name, "--snapshot", resolved.content_hash, "--workspace", str(layout.root)]
    )


def tab_title(resolved: ResolvedLoadout) -> str:
    """The loadout's label, or its name when it has none."""
    label = resolved.values.get("label")
    return label if isinstance(label, str) and label else resolved.name


def failure_message(error: OrcaCliError, folder: Path) -> str:
    """One clear sentence for an Orca failure: not running, folder unknown, or Orca's own words."""
    if error.code == "runtime_unavailable":
        return NOT_RUNNING
    if error.code == "selector_not_found":
        return FOLDER_UNKNOWN.format(folder=folder)
    return f"Orca could not open the terminal: {error}"


def open_tab(folder: Path, command: str, title: str, *, focus: bool) -> str:
    """Open a background tab (foreground with `focus`) in `folder` running `command`; return Orca's handle for it.

    Orca not installed, not running and not knowing the folder each exit non-zero with their own message.
    """
    from workflow_orca import OrcaCliError, OrcaCliPort

    try:
        return OrcaCliPort().terminal_create(str(folder), command=command, title=title, focus=focus)
    except FileNotFoundError:
        exit_error(NOT_INSTALLED)
    except OrcaCliError as error:
        exit_error(failure_message(error, folder))


def resume_command(
    layout: WorkspaceLayout, resolved: ResolvedLoadout, conversation: str | None, prompt_file: Path | None
) -> str:
    """`gw loadout resume <full hash> [<conversation>] --workspace <root> [--prompt-file <file>]`.

    A full hash names one snapshot and is refused when it is missing, so the tab can never fall back to the loadout
    file. The prompt itself is never in the command: only the path of the file that holds it.
    """
    args = ["gw", "loadout", "resume", resolved.content_hash]
    if conversation is not None:
        args.append(conversation)
    args += ["--workspace", str(layout.root)]
    if prompt_file is not None:
        args += ["--prompt-file", str(prompt_file)]
    return tab_command(args)


def open_resume_tab(
    layout: WorkspaceLayout,
    launch: LaunchResolution,
    conversation: str | None,
    prompt: str | None,
    folder: Path,
    *,
    focus: bool,
    json_output: bool,
) -> None:
    """Open the tab that resumes `launch`'s snapshot, handing a `prompt` over in a private file (D-016).

    The file is deleted when the tab cannot be opened, whatever the reason.
    """
    launching.launchable_agent(launch)
    assert launch.resolved is not None
    prompt_file = None if prompt is None else write_prompt_handoff(layout, prompt)
    try:
        command = resume_command(layout, launch.resolved, conversation, prompt_file)
        handle = open_tab(folder, command, tab_title(launch.resolved), focus=focus)
    except BaseException:
        if prompt_file is not None:
            prompt_file.unlink(missing_ok=True)
        raise
    report_tab(launch, handle, folder, json_output=json_output)


def open_launch_tab(
    layout: WorkspaceLayout, launch: LaunchResolution, folder: Path, *, focus: bool, json_output: bool
) -> None:
    """Open the tab that starts `launch`'s snapshot, then print its handle (or the JSON projection) and the warnings."""
    launching.launchable_agent(launch)
    assert launch.resolved is not None
    handle = open_tab(folder, snapshot_launch_command(layout, launch.resolved), tab_title(launch.resolved), focus=focus)
    report_tab(launch, handle, folder, json_output=json_output)


def report_tab(launch: LaunchResolution, handle: str, folder: Path, *, json_output: bool) -> None:
    """Print the new tab's handle (or its JSON projection) and the launch's warnings."""
    resolved, material = launch.resolved, launch.material
    assert resolved is not None
    assert material is not None
    title = tab_title(resolved)
    if json_output:
        emit(
            loadout_tab_payload(
                handle=handle,
                folder=str(folder),
                title=title,
                snapshot_hash=resolved.content_hash,
                warnings=material.warnings,
            )
        )
        return
    launching.print_warnings(material.warnings)
    typer.echo(f"opened terminal {handle} in {folder}")
