"""`gw-claude`: stands in front of `claude` and becomes it.

Orca's configured Claude command may be set to this program, so it sits in front of every Claude worker and
chat Orca starts. It must never be the reason Claude does not start (D-006). Three rules follow from that:

- It imports only the standard library until it has found a workspace by walking up from the working directory
  to a `workspace.yaml`. Outside a workspace it becomes `claude` at once. `gw_cli/__init__.py` must stay free
  of imports for the same reason: a console script imports its module's parent packages before this code runs.
- Any failure after it starts, including an import or syntax error in another gw module, starts `claude` with
  the arguments exactly as received.
- It finds `claude` on `PATH` and never itself, including when a `claude` on `PATH` is a link to `gw-claude`.

On POSIX it replaces its own process. Where a process cannot replace itself (Windows) it runs `claude` as a
child and passes on the exit code.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

CLAUDE = "claude"
MANIFEST = "workspace.yaml"
NO_CLAUDE_EXIT = 127
NOT_STARTED_EXIT = 126


def find_workspace(start: Path) -> Path | None:
    """The nearest directory at or above *start* holding a `workspace.yaml`, or None."""
    for directory in (start, *start.parents):
        if (directory / MANIFEST).is_file():
            return directory
    return None


#: `claude` subcommands: a start that names one is not a session.
SUBCOMMANDS = frozenset(
    {"agents", "auth", "config", "doctor", "install", "mcp", "migrate-installer", "plugin", "setup-token", "update"}
)
_NOT_A_SESSION = frozenset({"-p", "--print", "--version", "-v", "-h", "--help"})
HANDLE_VARIABLE = "ORCA_TERMINAL_HANDLE"


def worker_handle(argv: Sequence[str], environ: Mapping[str, str]) -> str | None:
    """The Orca terminal handle when this start can be a worker's, else None. Standard library only.

    A worker's start is an interactive one in an Orca terminal, or a chat whose handle starts with
    `structworker_`: either way `ORCA_TERMINAL_HANDLE` is set. A user's own chat has none. `-p`, `--print`,
    `--version`, help and a subcommand are never a session. Only arguments before a `--` are looked at.
    """
    handle = environ.get(HANDLE_VARIABLE, "")
    if not handle:
        return None
    options = list(argv)
    if "--" in options:
        options = options[: options.index("--")]
    if _NOT_A_SESSION.intersection(options):
        return None
    if options and options[0] in SUBCOMMANDS:
        return None
    return handle


def apply_loadout(workspace: Path, argv: Sequence[str], environ: Mapping[str, str]) -> list[str]:
    """Where a workspace has been found, return the arguments `claude` should start with.

    This is the one place a loadout note is applied. Anything it imports beyond the standard library must be
    imported here, inside this function, never at module level: `main` falls back to the original arguments on
    any exception it raises, including an import or syntax error in another gw module.
    """
    handle = worker_handle(argv, environ)
    if handle is None:
        return list(argv)
    from gw_cli.claude_loadout import launch_for_worker

    return launch_for_worker(workspace, Path.cwd(), argv, handle)


def _is_self(candidate: str, own: set[str]) -> bool:
    try:
        real = os.path.realpath(candidate)
    except OSError:
        return True
    if real in own or Path(real).stem == "gw-claude":
        return True
    return any(Path(o).exists() and Path(real).samefile(o) for o in own)


def _own_paths() -> set[str]:
    own: set[str] = set()
    program = sys.argv[0] if sys.argv and sys.argv[0] else ""
    if program:
        found = program if os.sep in program else shutil.which(program)
        if found:
            own.add(os.path.realpath(found))
    own.add(os.path.realpath(__file__))
    return own


def find_program(name: str, path: str | None = None) -> str | None:
    """The first program called *name* on *path* (default `PATH`) that is not this program.

    Shared with `gw loadout launch`, so it stays standard library only. A candidate that resolves to
    `gw-claude` is never returned, whatever *name* it is found under.
    """
    search = os.environ.get("PATH", os.defpath) if path is None else path
    own = _own_paths()
    for directory in search.split(os.pathsep):
        if not directory:
            continue
        found = shutil.which(name, path=directory)
        if found and not _is_self(found, own):
            return found
    return None


def find_claude(path: str | None = None) -> str | None:
    """The first `claude` on *path* (default `PATH`) that is not this program."""
    return find_program(CLAUDE, path)


def _arguments(argv: Sequence[str]) -> list[str]:
    try:
        workspace = find_workspace(Path.cwd())
        if workspace is None:
            return list(argv)
        return apply_loadout(workspace, argv, os.environ)
    except Exception:  # nothing here may stop claude from starting
        return list(argv)


def start(
    claude: str,
    args: Sequence[str],
    *,
    replace: bool | None = None,
    name: str = CLAUDE,
    env: Mapping[str, str] | None = None,
) -> int:
    """Become the program at *claude* (POSIX) or run it as a child and return its exit code (Windows).

    *name* is the program's own `argv[0]`; *env* is its whole environment (default: the caller's).
    """
    if replace is None:
        replace = os.name == "posix"
    sys.stdout.flush()
    sys.stderr.flush()
    if replace:
        if env is None:
            os.execv(claude, [name, *args])
        else:
            os.execve(claude, [name, *args], dict(env))
    return subprocess.run([claude, *args], env=None if env is None else dict(env), check=False).returncode


def main(argv: Sequence[str] | None = None) -> int:
    received = list(sys.argv[1:] if argv is None else argv)
    claude = find_claude()
    if claude is None:
        print("gw-claude: no `claude` found on PATH", file=sys.stderr)
        return NO_CLAUDE_EXIT
    args = _arguments(received)
    try:
        return start(claude, args)
    except OSError as exc:
        print(f"gw-claude: could not start {claude}: {exc.strerror or exc}", file=sys.stderr)
        return NOT_STARTED_EXIT


def run() -> None:
    """Console-script entry point."""
    sys.exit(main())


if __name__ == "__main__":
    run()
