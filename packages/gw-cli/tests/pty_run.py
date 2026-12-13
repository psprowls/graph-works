"""Run a command on a pseudo-terminal, with stand-in agents on `PATH`. POSIX only.

Plain functions imported by name, following `helpers.py`. A test that spawns `gw` as a process must build its
environment with `clean_environment`: this suite runs inside Orca terminals and Claude sessions, whose
`ORCA_*` and `CLAUDE*` variables change how `gw-claude` and the launch verbs behave.
"""

from __future__ import annotations

import os
import select
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

#: Variables a caller's session sets that a launched process must not inherit from the test runner.
_DROPPED_PREFIXES = ("ORCA_", "CLAUDE", "STAND_IN_", "GRAPH_WORKS", "GW_")

_STAND_IN = f"""#!{sys.executable}
import json, os, stat, sys
record = {{
    "argv0": sys.argv[0],
    "args": sys.argv[1:],
    "cwd": os.getcwd(),
    "env": {{
        k: v
        for k, v in os.environ.items()
        if k in os.environ.get("STAND_IN_KEYS", "").split(",") or k == "CLAUDE_CODE_PLUGIN_DIRS"
    }},
    "tty": [os.isatty(0), os.isatty(1)],
}}
args = sys.argv[1:]
if "--settings" in args:
    path = args[args.index("--settings") + 1]
    with open(path, encoding="utf-8") as handle:
        record["settings"] = json.load(handle)
    record["settings_path"] = path
    record["settings_mode"] = stat.S_IMODE(os.stat(path).st_mode)
with open(os.environ["STAND_IN_RECORD"], "w", encoding="utf-8", newline="\\n") as handle:
    json.dump(record, handle)
sys.exit(int(os.environ.get("STAND_IN_EXIT", "0")))
"""


def install_stand_ins(directory: Path, *names: str) -> Path:
    """Write a recording stand-in program for each of `names` into `directory`; return it.

    A stand-in never reads standard input, so it does not block on a terminal.
    """
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        program = directory / name
        program.write_text(_STAND_IN, encoding="utf-8", newline="\n")
        program.chmod(0o755)
    return directory


def clean_environment(path_dirs: Sequence[Path], extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The caller's environment minus `ORCA_*`, `CLAUDE*`, `STAND_IN_*`, `GRAPH_WORKS*`, `GW_*`; `PATH` is fixed."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(_DROPPED_PREFIXES)}
    env["PATH"] = os.pathsep.join(str(d) for d in path_dirs)
    env.update(extra or {})
    return env


@dataclass(frozen=True, slots=True)
class PtyRun:
    returncode: int
    terminal_output: str
    stderr: str


def run_on_pty(argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout: float = 60.0) -> PtyRun:
    """Run `argv` with its standard input and output on a pseudo-terminal and standard error on a pipe."""
    import pty

    master, slave = pty.openpty()
    process = subprocess.Popen(
        list(argv), cwd=cwd, env=dict(env), stdin=slave, stdout=slave, stderr=subprocess.PIPE, close_fds=True
    )
    os.close(slave)
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                raise TimeoutError(f"{list(argv)} did not finish in {timeout}s")
            ready, _, _ = select.select([master], [], [], min(remaining, 0.5))
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:  # EIO on Linux once every slave descriptor is closed
                break
            if not chunk:
                break
            output += chunk
        assert process.stderr is not None
        error = process.stderr.read()
        process.wait(timeout=max(deadline - time.monotonic(), 1.0))
    finally:
        os.close(master)
        if process.stderr is not None:
            process.stderr.close()
    return PtyRun(
        process.returncode,
        output.decode("utf-8", "replace").replace("\r\n", "\n"),
        error.decode("utf-8", "replace"),
    )
