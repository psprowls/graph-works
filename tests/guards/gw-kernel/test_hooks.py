"""The `gw_kernel.hooks` tests that need the real plugin hook scripts, directly or through `uv build`.

The merge and remove behavior, over a temp scripts directory, is `packages/gw-kernel/tests/test_hooks.py`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from pathlib import Path

from guard_paths import REPO
from gw_kernel.hooks import HookWiring, apply


def test_enable_uses_packaged_default_script_directory(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    result = apply("enable", "transcript", repo_root)
    assert result.added == ("session-end-transcript-capture.py",)


def test_default_scripts_dir_resolves_every_wiring_script():
    from gw_kernel.hooks import _default_scripts_dir

    default_dir = _default_scripts_dir()
    assert default_dir.is_dir()
    # A source checkout resolves to the plugin tree, not the packaged copy.
    assert default_dir.as_posix().endswith("/plugins/gw/hooks/examples")
    for wiring in HookWiring.for_feature("transcript"):
        assert (default_dir / wiring.script).is_file()


def _assert_wheel_enables_every_hook(wheel: Path, tmp_path: Path) -> None:
    site_packages = tmp_path / "site-packages"
    with zipfile.ZipFile(wheel) as archive:
        script = "gw_kernel/_hook_scripts/session-end-transcript-capture.py"
        assert script in archive.namelist()
        assert b"from gw_" + b"pipeline.transcript_capture import" in archive.read(script)
        metadata = archive.read("gw_kernel-0.7.0.dist-info/METADATA").decode("utf-8")
        assert "Name: gw-kernel\n" in metadata
        assert "Version: 0.7.0\n" in metadata
        archive.extractall(site_packages)

    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    smoke = """
import json
import os
import shlex
import subprocess
import sys
from datetime import date
from pathlib import Path, PurePath

import gw_kernel
from gw_kernel import apply_init, plan_init
from gw_kernel.hooks import apply

assert Path(gw_kernel.__file__).resolve().is_relative_to(Path(sys.argv[2]).resolve())
repo_root = Path(sys.argv[1])
transcript = apply("enable", "transcript", repo_root)
settings = json.loads(transcript.settings_path.read_text(encoding="utf-8"))
commands = [
    hook["command"]
    for entries in settings["hooks"].values()
    for entry in entries
    for hook in entry["hooks"]
]
assert transcript.added == ("session-end-transcript-capture.py",)
assert len(commands) == 1
command = commands[0]
if sys.platform == "win32":
    tokens = [t.strip('"') for t in shlex.split(command, posix=False)]
else:
    tokens = shlex.split(command)
assert tokens[0] == sys.executable
assert PurePath(tokens[-1]).parts[-2:] == ("_hook_scripts", "session-end-transcript-capture.py")

layout = apply_init(plan_init(repo_root / ".works", today=date(2026, 8, 23), topic="Hook test")).layout
work_path = "work/feature-installed-hook"
page = layout.bundle_dir / f"{work_path}.md"
page.parent.mkdir(parents=True, exist_ok=True)
page.write_text("---\\ntype: Feature\\n---\\n", encoding="utf-8")
layout.cache_dir.mkdir(parents=True, exist_ok=True)
(layout.cache_dir / "active-work.json").write_text(
    json.dumps({"path": work_path, "phase": "execute"}) + "\\n",
    encoding="utf-8",
)
source = repo_root / "session.jsonl"
source.write_text('{"event":"installed"}\\n', encoding="utf-8")
environment = os.environ.copy()
environment["GRAPH_WORKS_DIR"] = str(layout.root)
environment["GRAPH_WORKS_TRANSCRIPT_CAPTURE_TRACE_LOG"] = str(repo_root / "trace.log")
completed = subprocess.run(
    commands[0],
    shell=True,
    cwd=repo_root,
    env=environment,
    input=json.dumps({"session_id": "installed-wheel", "transcript_path": str(source)}),
    capture_output=True,
    text=True,
)
assert completed.returncode == 0, completed.stderr
destination = layout.bundle_dir / work_path / "references" / "03-execute-transcript.jsonl"
assert destination.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")
"""
    environ = os.environ.copy()
    environ["PYTHONPATH"] = str(site_packages)
    completed = subprocess.run(
        [sys.executable, "-c", smoke, str(repo_root), str(site_packages)],
        cwd=tmp_path,
        env=environ,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_built_wheel_enables_every_hook_from_packaged_scripts(tmp_path):
    """A wheel install must not depend on the monorepo's plugin checkout."""
    dist_dir = tmp_path / "dist"
    subprocess.run(
        [
            "uv",
            "build",
            "--wheel",
            "packages/gw-kernel",
            "--out-dir",
            str(dist_dir),
        ],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(dist_dir.glob("gw_kernel-0.7.0-*.whl"))

    _assert_wheel_enables_every_hook(wheel, tmp_path)


def test_sdist_builds_a_wheel_with_every_packaged_hook(tmp_path):
    """The source distribution must carry everything needed for its wheel."""
    sdist_dir = tmp_path / "sdist"
    subprocess.run(
        [
            "uv",
            "build",
            "--package",
            "gw-kernel",
            "--sdist",
            "--out-dir",
            str(sdist_dir),
        ],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    )
    sdist = next(sdist_dir.glob("gw_kernel-0.7.0.tar.gz"))
    wheel_dir = tmp_path / "wheel-from-sdist"
    completed = subprocess.run(
        ["uv", "build", str(sdist), "--wheel", "--out-dir", str(wheel_dir)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    wheel = next(wheel_dir.glob("gw_kernel-0.7.0-*.whl"))

    _assert_wheel_enables_every_hook(wheel, tmp_path / "smoke")
