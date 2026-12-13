"""The pure half of applying a loadout to a Claude command line: settings merge and argument insertion."""

from __future__ import annotations

import pytest
from loadouts_io import (
    LaunchMaterial,
    SettingsArgumentError,
    insert_arguments,
    join_launch,
    loadout_arguments,
    merge_settings,
    parse_settings_object,
    take_settings_argument,
)


def test_objects_merge_key_by_key_and_the_loadout_wins_a_clash() -> None:
    base = {"fastMode": False, "env": {"A": "1", "B": "2"}, "outputStyle": "x"}
    overlay = {"env": {"B": "9", "C": "3"}, "outputStyle": "y"}
    assert merge_settings(base, overlay) == {
        "fastMode": False,
        "env": {"A": "1", "B": "9", "C": "3"},
        "outputStyle": "y",
    }


def test_hook_lists_from_both_sides_are_kept_base_first() -> None:
    base = {"hooks": {"SessionStart": [{"matcher": "a"}], "Stop": [{"matcher": "s"}]}}
    overlay = {"hooks": {"SessionStart": [{"matcher": "b"}], "PreToolUse": [{"matcher": "p"}]}}
    assert merge_settings(base, overlay) == {
        "hooks": {
            "SessionStart": [{"matcher": "a"}, {"matcher": "b"}],
            "Stop": [{"matcher": "s"}],
            "PreToolUse": [{"matcher": "p"}],
        }
    }


def test_other_lists_and_scalars_are_replaced_by_the_loadout() -> None:
    assert merge_settings({"permissions": {"allow": ["a"]}, "k": 1}, {"permissions": {"allow": ["b"]}, "k": [2]}) == {
        "permissions": {"allow": ["b"]},
        "k": [2],
    }


def test_merging_changes_neither_input() -> None:
    base = {"hooks": {"Stop": [1]}, "env": {"A": "1"}}
    overlay = {"hooks": {"Stop": [2]}, "env": {"B": "2"}}
    merge_settings(base, overlay)
    assert base == {"hooks": {"Stop": [1]}, "env": {"A": "1"}}
    assert overlay == {"hooks": {"Stop": [2]}, "env": {"B": "2"}}


def test_the_last_settings_flag_is_taken_in_both_forms_and_every_one_removed() -> None:
    rest, value = take_settings_argument(["--a", "--settings", "one", "--b", "--settings=two", "c"])
    assert (rest, value) == (["--a", "--b", "c"], "two")
    rest, value = take_settings_argument(["--settings=one", "--settings", "two"])
    assert (rest, value) == ([], "two")


def test_no_settings_flag_leaves_the_arguments_alone() -> None:
    assert take_settings_argument(["--a", "b"]) == (["--a", "b"], None)


def test_a_settings_flag_after_double_dash_is_a_positional_and_untouched() -> None:
    rest, value = take_settings_argument(["--", "--settings", "x"])
    assert (rest, value) == (["--", "--settings", "x"], None)


def test_a_settings_flag_with_no_value_is_an_error_that_quotes_nothing() -> None:
    with pytest.raises(SettingsArgumentError):
        take_settings_argument(["--a", "--settings"])


def test_arguments_go_before_double_dash_or_at_the_end() -> None:
    extra = ["--plugin-dir", "/p"]
    assert insert_arguments(["--a", "b", "--", "--c"], extra) == ["--a", "b", "--plugin-dir", "/p", "--", "--c"]
    assert insert_arguments(["--a"], extra) == ["--a", "--plugin-dir", "/p"]
    assert insert_arguments([], extra) == extra


def test_settings_text_parses_to_an_object_or_to_none() -> None:
    assert parse_settings_object('{"a": 1}') == {"a": 1}
    for bad in ("", "{", "[1]", "3", "null", '{"a": "secret-value"'):
        assert parse_settings_object(bad) is None


def test_loadout_arguments_name_each_plugin_dir_then_the_settings_file() -> None:
    assert loadout_arguments(["/a", "/b"], "/s.json") == [
        "--plugin-dir",
        "/a",
        "--plugin-dir",
        "/b",
        "--settings",
        "/s.json",
    ]
    assert loadout_arguments([], None) == []
    assert loadout_arguments(["/a"], None) == ["--plugin-dir", "/a"]


def test_a_launch_puts_every_loadout_flag_before_the_prompt_and_before_any_double_dash() -> None:
    plain = LaunchMaterial(args=("--model", "m", "go"), plugin_dirs=("/p",), prompt_args=("go",))
    assert join_launch(plain, "/s.json") == ["--model", "m", "--plugin-dir", "/p", "--settings", "/s.json", "go"]
    dashed = LaunchMaterial(args=("--model", "m", "--", "-x"), prompt_args=("--", "-x"))
    assert join_launch(dashed, "/s.json") == ["--model", "m", "--settings", "/s.json", "--", "-x"]
    bare = LaunchMaterial(args=("--model", "m"))
    assert join_launch(bare, None) == ["--model", "m"]
    assert join_launch(LaunchMaterial(args=("go",), prompt_args=("go",)), None) == ["go"]
