"""`gw_kernel.hooks.apply` over a temp repo_root and a temp scripts_dir
-- one scenario per behavior the ported merge/remove primitive locks: enable,
disable, idempotency, dedup, and the unrelated-content round trip.

`transcript` is the only feature since `gates` was retired, so it is the
subject of every scenario. The multi-wiring cases `gates` used to carry are
gone with it -- `for_feature` still returns a tuple, and the enable/disable
loops still iterate, but nothing exercises them at length > 1 any more."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from gw_kernel import hooks
from gw_kernel.hooks import HooksError, HookWiring, apply


def _write_script(scripts_dir: Path, name: str) -> None:
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / name).write_text("#!/bin/sh\n", encoding="utf-8")


def _transcript_scripts_dir(tmp_path: Path) -> Path:
    scripts = tmp_path / "scripts"
    _write_script(scripts, "session-end-transcript-capture.py")
    return scripts


def _settings_file(repo_root: Path) -> Path:
    return repo_root / ".claude" / "settings.local.json"


def _settings(repo_root: Path) -> dict:
    return json.loads(_settings_file(repo_root).read_text(encoding="utf-8"))


def _seed_settings(repo_root: Path, data: object) -> None:
    path = _settings_file(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_hook_internal_type_helpers_cover_runtime_variants(tmp_path: Path) -> None:
    assert [hooks._json_type(value) for value in (True, "s", 1.5, object())] == [
        "boolean",
        "string",
        "number",
        "object",
    ]
    assert hooks._validate_settings(tmp_path / "settings.json", {"hooks": {"Stop": [{}]}}) == {"hooks": {"Stop": [{}]}}


def test_settings_read_oserror_is_wrapped(tmp_path: Path, monkeypatch) -> None:
    repo_root = tmp_path / "repo"
    target = _settings_file(repo_root)
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    real_read = Path.read_text

    def fail_read(path: Path, *args, **kwargs):
        if path == target:
            raise OSError("unreadable")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_read)
    with pytest.raises(HooksError, match="could not read settings"):
        apply("disable", "transcript", repo_root)


def test_enable_registers_the_feature_hook_under_its_event(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)

    result = apply("enable", "transcript", repo_root, scripts_dir=scripts)

    assert result.changed is True
    assert result.added == ("session-end-transcript-capture.py",)
    assert result.removed == ()
    assert result.skipped == ()

    settings = _settings(repo_root)
    # No feature manages `permissions` since `gates` was retired; `apply` must
    # not invent the block on the way past.
    assert "permissions" not in settings
    session_end = settings["hooks"]["SessionEnd"]
    assert len(session_end) == 1
    assert session_end[0]["matcher"] == ""
    assert "session-end-transcript-capture.py" in session_end[0]["hooks"][0]["command"]


def test_double_enable_is_idempotent(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)

    first = apply("enable", "transcript", repo_root, scripts_dir=scripts)
    second = apply("enable", "transcript", repo_root, scripts_dir=scripts)

    assert first.changed is True
    assert second.changed is False
    assert second.added == ()
    assert second.skipped == ("session-end-transcript-capture.py",)


def test_disable_removes_exactly_what_enable_added(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)

    enabled = apply("enable", "transcript", repo_root, scripts_dir=scripts)
    disabled = apply("disable", "transcript", repo_root, scripts_dir=scripts)

    assert disabled.changed is True
    assert disabled.removed == enabled.added
    settings = _settings(repo_root)
    assert "hooks" not in settings
    assert "permissions" not in settings


def test_disable_trims_a_mixed_hooks_entry_and_leaves_other_events_alone(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_settings(
        repo_root,
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": 'bash "/other/thing.sh"'}]}
                ],
                "SessionEnd": [
                    {
                        "matcher": "",
                        "hooks": [
                            {"type": "command", "command": "python /x/session-end-transcript-capture.py"},
                            {"type": "command", "command": 'bash "/x/unrelated.sh"'},
                        ],
                    }
                ],
            }
        },
    )
    scripts = _transcript_scripts_dir(tmp_path)

    result = apply("disable", "transcript", repo_root, scripts_dir=scripts)

    assert "session-end-transcript-capture.py" in result.removed
    settings = _settings(repo_root)
    session_end = settings["hooks"]["SessionEnd"]
    assert len(session_end) == 1
    assert len(session_end[0]["hooks"]) == 1
    assert "unrelated.sh" in session_end[0]["hooks"][0]["command"]
    assert settings["hooks"]["PreToolUse"] == [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": 'bash "/other/thing.sh"'}]}
    ]


def test_disable_when_absent_is_a_noop_and_does_not_create_the_settings_file(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    result = apply("disable", "transcript", repo_root)

    assert result.changed is False
    assert result.removed == ()
    assert not _settings_file(repo_root).exists()


def test_a_user_owned_permissions_deny_survives_a_write(tmp_path):
    """The retired `gates` feature managed `permissions.deny: ["EnterPlanMode"]`.

    Nothing manages it now, so the entry is ordinary user content: a `disable`
    that actually rewrites the file must carry it through untouched. Seeded
    alongside a real hook so the write path runs -- a no-op `disable` would
    prove nothing, because it never writes.
    """
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_settings(
        repo_root,
        {
            "hooks": {
                "SessionEnd": [
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": "python /x/session-end-transcript-capture.py"}],
                    }
                ]
            },
            "permissions": {"deny": ["EnterPlanMode"]},
        },
    )
    scripts = _transcript_scripts_dir(tmp_path)

    result = apply("disable", "transcript", repo_root, scripts_dir=scripts)

    assert result.changed is True
    assert result.removed == ("session-end-transcript-capture.py",)
    settings = _settings(repo_root)
    assert settings["permissions"]["deny"] == ["EnterPlanMode"]


def test_enable_raises_hookserror_when_the_script_file_is_missing(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    empty_scripts = tmp_path / "empty-scripts"
    empty_scripts.mkdir()

    with pytest.raises(HooksError):
        apply("enable", "transcript", repo_root, scripts_dir=empty_scripts)

    assert not _settings_file(repo_root).exists()


def test_malformed_settings_json_raises_hookserror(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    target = _settings_file(repo_root)
    target.parent.mkdir()
    target.write_text("{", encoding="utf-8")

    with pytest.raises(HooksError, match="is not valid JSON"):
        apply("disable", "transcript", repo_root)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ([], "top-level JSON value must be an object, got array"),
        ({"hooks": []}, "`hooks` must be an object, got array"),
        ({"hooks": {"Stop": {}}}, "`hooks.Stop` must be an array, got object"),
        ({"hooks": {"Stop": [None]}}, "`hooks.Stop[0]` must be an object, got null"),
        (
            {"hooks": {"Stop": [{"hooks": {}}]}},
            "`hooks.Stop[0].hooks` must be an array, got object",
        ),
        (
            {"hooks": {"Stop": [{"hooks": [None]}]}},
            "`hooks.Stop[0].hooks[0]` must be an object, got null",
        ),
        (
            {"hooks": {"Stop": [{"hooks": [{"command": 7}]}]}},
            "`hooks.Stop[0].hooks[0].command` must be a string, got integer",
        ),
        ({"permissions": []}, "`permissions` must be an object, got array"),
        ({"permissions": {"deny": {}}}, "`permissions.deny` must be an array, got object"),
        (
            {"permissions": {"deny": [7]}},
            "`permissions.deny[0]` must be a string, got integer",
        ),
    ],
)
def test_malformed_settings_shapes_raise_hookserror(tmp_path, settings, message):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_settings(repo_root, settings)

    with pytest.raises(HooksError, match=re.escape(message)):
        apply("disable", "transcript", repo_root)


def test_settings_write_failure_raises_hookserror(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)
    target = _settings_file(repo_root)
    real_write_text = Path.write_text

    def fail_target_write(path: Path, *args, **kwargs):
        if path == target:
            raise OSError("disk full")
        return real_write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_target_write)

    with pytest.raises(HooksError, match=r"could not write settings.*disk full"):
        apply("enable", "transcript", repo_root, scripts_dir=scripts)


def test_unrelated_existing_settings_content_round_trips_through_enable(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_settings(
        repo_root,
        {
            "hooks": {
                "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": 'bash "/other/thing.sh"'}]}]
            },
            "permissions": {"allow": ["Read"]},
            "env": {"FOO": "bar"},
        },
    )
    scripts = _transcript_scripts_dir(tmp_path)

    apply("enable", "transcript", repo_root, scripts_dir=scripts)

    settings = _settings(repo_root)
    assert settings["hooks"]["PreToolUse"] == [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": 'bash "/other/thing.sh"'}]}
    ]
    assert settings["permissions"] == {"allow": ["Read"]}
    assert settings["env"] == {"FOO": "bar"}
    assert "session-end-transcript-capture.py" in settings["hooks"]["SessionEnd"][0]["hooks"][0]["command"]


def test_disable_leaves_an_unrelated_entry_on_the_same_event_untouched(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_settings(
        repo_root,
        {
            "hooks": {
                "SessionEnd": [
                    {
                        "matcher": "SomeOtherMatcher",
                        "hooks": [{"type": "command", "command": 'bash "/x/unrelated-session-end-hook.sh"'}],
                    },
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": "python /x/session-end-transcript-capture.py"}],
                    },
                ]
            },
            "permissions": {"allow": ["Read"]},
            "env": {"FOO": "bar"},
        },
    )
    scripts = _transcript_scripts_dir(tmp_path)

    result = apply("disable", "transcript", repo_root, scripts_dir=scripts)

    assert "session-end-transcript-capture.py" in result.removed
    settings = _settings(repo_root)
    assert settings["hooks"]["SessionEnd"] == [
        {
            "matcher": "SomeOtherMatcher",
            "hooks": [{"type": "command", "command": 'bash "/x/unrelated-session-end-hook.sh"'}],
        }
    ]
    assert settings["permissions"] == {"allow": ["Read"]}
    assert settings["env"] == {"FOO": "bar"}


def test_apply_raises_hookserror_on_unknown_action(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)

    with pytest.raises(HooksError):
        apply("bogus", "transcript", repo_root, scripts_dir=scripts)  # type: ignore[arg-type]


def test_for_feature_raises_hookserror_on_unknown_feature():
    with pytest.raises(HooksError):
        HookWiring.for_feature("bogus")  # type: ignore[arg-type]


def test_enable_over_a_legacy_sh_registration_replaces_it(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_settings(
        repo_root,
        {
            "hooks": {
                "SessionEnd": [
                    {
                        "matcher": "",
                        "hooks": [
                            {
                                "type": "command",
                                "command": (
                                    'GRAPH_WORKS_PYTHON=/usr/bin/python3 bash "/x/session-end-transcript-capture.sh"'
                                ),
                            }
                        ],
                    }
                ]
            }
        },
    )
    scripts = _transcript_scripts_dir(tmp_path)

    result = apply("enable", "transcript", repo_root, scripts_dir=scripts)

    assert result.changed is True
    assert result.removed == ("session-end-transcript-capture.sh",)
    assert result.added == ("session-end-transcript-capture.py",)
    assert result.skipped == ()
    settings = _settings(repo_root)
    session_end = settings["hooks"]["SessionEnd"]
    assert len(session_end) == 1
    commands = [h["command"] for entry in session_end for h in entry["hooks"]]
    assert len(commands) == 1
    assert "session-end-transcript-capture.py" in commands[0]
    assert "session-end-transcript-capture.sh" not in commands[0]


def test_enable_when_current_already_present_ignores_a_stale_legacy_entry(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)
    current = hooks._hook_command(scripts / "session-end-transcript-capture.py")
    _seed_settings(
        repo_root,
        {
            "hooks": {
                "SessionEnd": [
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": "bash /x/session-end-transcript-capture.sh"}],
                    },
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": current}],
                    },
                ]
            }
        },
    )

    result = apply("enable", "transcript", repo_root, scripts_dir=scripts)

    assert result.changed is False
    assert result.skipped == ("session-end-transcript-capture.py",)
    assert result.added == ()
    assert result.removed == ()


def test_disable_removes_both_current_and_legacy_registrations(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    _seed_settings(
        repo_root,
        {
            "hooks": {
                "SessionEnd": [
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": "bash /x/session-end-transcript-capture.sh"}],
                    },
                    {
                        "matcher": "",
                        "hooks": [{"type": "command", "command": "python /x/session-end-transcript-capture.py"}],
                    },
                ]
            }
        },
    )
    scripts = _transcript_scripts_dir(tmp_path)

    result = apply("disable", "transcript", repo_root, scripts_dir=scripts)

    assert result.changed is True
    assert set(result.removed) == {"session-end-transcript-capture.sh", "session-end-transcript-capture.py"}
    settings = _settings(repo_root)
    assert "hooks" not in settings


@pytest.mark.parametrize(
    ("platform_name", "expected"),
    [
        ("win32", '"C:\\Program Files\\Python\\python.exe" "C:\\repo\\hook script.py"'),
        ("linux", "/usr/bin/python3 '/repo/hook script.py'"),
        ("darwin", "/usr/bin/python3 '/repo/hook script.py'"),
    ],
)
def test_quote_command_renders_per_platform(platform_name, expected):
    if platform_name == "win32":
        argv = ["C:\\Program Files\\Python\\python.exe", "C:\\repo\\hook script.py"]
    else:
        argv = ["/usr/bin/python3", "/repo/hook script.py"]

    assert hooks._quote_command(argv, platform_name=platform_name) == expected


@pytest.mark.parametrize("char", list("&|<>^()"))
def test_win32_quoting_force_quotes_cmd_metacharacters(char):
    argv = [f"C:\\a{char}b\\py.exe", "C:\\repo\\hook.py"]

    assert hooks._quote_command(argv, platform_name="win32") == f'"C:\\a{char}b\\py.exe" C:\\repo\\hook.py'


def test_win32_quoting_refuses_percent():
    with pytest.raises(hooks.HooksError, match="%"):
        hooks._quote_command(["C:\\100%\\py.exe", "x.py"], platform_name="win32")


def test_posix_quoting_is_unchanged_for_metacharacters():
    assert hooks._quote_command(["/a&b/py", "x"], platform_name="linux") == "'/a&b/py' x"


def test_reenable_repairs_a_stale_interpreter_path(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)
    apply("enable", "transcript", repo_root, scripts_dir=scripts)
    data = _settings(repo_root)
    hook = data["hooks"]["SessionEnd"][0]["hooks"][0]
    hook["command"] = "/gone/venv/bin/python " + hook["command"].split(" ", 1)[1]
    _settings_file(repo_root).write_text(json.dumps(data), encoding="utf-8")

    result = apply("enable", "transcript", repo_root, scripts_dir=scripts)

    assert result.changed is True
    assert result.updated == ("session-end-transcript-capture.py",)
    assert result.added == () and result.skipped == ()
    session_end = _settings(repo_root)["hooks"]["SessionEnd"]
    assert len(session_end) == 1
    assert session_end[0]["hooks"][0]["command"] == hooks._hook_command(scripts / "session-end-transcript-capture.py")


def test_reenable_with_identical_command_writes_nothing(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    scripts = _transcript_scripts_dir(tmp_path)
    apply("enable", "transcript", repo_root, scripts_dir=scripts)
    before = _settings_file(repo_root).read_bytes()

    result = apply("enable", "transcript", repo_root, scripts_dir=scripts)

    assert result.changed is False
    assert result.updated == ()
    assert _settings_file(repo_root).read_bytes() == before


def test_hook_command_binds_the_running_interpreter_and_quotes_for_this_platform(tmp_path):
    script = tmp_path / "hook.py"

    command = hooks._hook_command(script)

    assert command == hooks._quote_command([sys.executable, str(script)])
