"""`gw config hooks enable` with no scripts override registers the real plugin hook script.

The CLI routing tests are `packages/gw-cli/tests/test_config_cli_hooks.py`.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path, PurePath

from gw_cli.config_cli.main import config_app
from typer.testing import CliRunner

runner = CliRunner()


def test_enable_transcript_uses_the_real_default_script(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    result = runner.invoke(config_app, ["hooks", "enable", "transcript", "--repo", str(repo)])

    assert result.exit_code == 0
    settings_path = repo / ".claude" / "settings.local.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    command = settings["hooks"]["SessionEnd"][0]["hooks"][0]["command"]
    if sys.platform == "win32":
        tokens = [t.strip('"') for t in shlex.split(command, posix=False)]
    else:
        tokens = shlex.split(command)
    assert tokens[0] == sys.executable
    # The command is host-quoted argv, so this recovers the script path
    # verbatim on every host; compare it as a path, not as a byte suffix,
    # because str(Path) is backslash-separated on Windows and the property
    # under test is path identity.
    script = PurePath(tokens[-1])
    assert script.parts[-5:] == (
        "plugins",
        "gw",
        "hooks",
        "examples",
        "session-end-transcript-capture.py",
    )
