"""The shape of the loadout projections, pinned as full literals."""

from __future__ import annotations

import json
from pathlib import Path

from gw_wire import loadout
from loadouts_io import (
    Finding,
    LaunchMaterial,
    Loadout,
    LoadoutListing,
    PluginEntry,
    Resolution,
    ResolvedLoadout,
    Source,
)

_SHARED = Path("loadouts/reviewer.md")
_LOCAL = Path("loadouts/scratch.local.md")


def test_finding_payload_shape() -> None:
    assert loadout.finding_payload(Finding("error", "unknown field 'x'", _SHARED)) == {
        "severity": "error",
        "message": "unknown field 'x'",
        "file": str(_SHARED),
    }


def test_loadout_list_payload_shape() -> None:
    reviewer = Loadout(
        name="reviewer",
        layer="shared",
        path=_SHARED,
        agent="claude",
        label="Reviewer",
        description="Reads diffs",
        icon="eye",
        color="blue",
        findings=(Finding("warning", "the body is not sent to the agent", _SHARED),),
    )
    scratch = Loadout(
        name="scratch",
        layer="local",
        path=_LOCAL,
        findings=(Finding("error", "missing field `agent`", _LOCAL),),
    )
    skipped = Finding("warning", "skipped: 'Bad' is not a loadout name", Path("loadouts/Bad.md"))

    assert loadout.loadout_list_payload(LoadoutListing((reviewer, scratch), (skipped,))) == {
        "loadouts": [
            {
                "name": "reviewer",
                "label": "Reviewer",
                "description": "Reads diffs",
                "icon": "eye",
                "color": "blue",
                "agent": "claude",
                "layer": "shared",
                "path": str(_SHARED),
                "has_errors": False,
                "findings": [
                    {
                        "severity": "warning",
                        "message": "the body is not sent to the agent",
                        "file": str(_SHARED),
                    }
                ],
            },
            {
                "name": "scratch",
                "label": None,
                "description": None,
                "icon": None,
                "color": None,
                "agent": None,
                "layer": "local",
                "path": str(_LOCAL),
                "has_errors": True,
                "findings": [{"severity": "error", "message": "missing field `agent`", "file": str(_LOCAL)}],
            },
        ],
        "findings": [
            {
                "severity": "warning",
                "message": "skipped: 'Bad' is not a loadout name",
                "file": str(Path("loadouts/Bad.md")),
            }
        ],
    }


def test_loadout_show_payload_shape() -> None:
    file_source = Source("file", file="a.md", layer="shared")
    warn = Finding("warning", "w", _SHARED)
    resolved = ResolvedLoadout(
        name="a",
        layer="shared",
        agent="claude",
        values={"agent": "claude", "model": "m", "plugins": ["x@m"]},
        sources={"agent": file_source, "model": Source("override"), "plugins": file_source},
        entry_sources={"plugins": {"x@m": Source("parent", "b.md", "local", "b")}},
        plugins=(PluginEntry("ref", "x@m"),),
        findings=(warn,),
        content_hash="h",
    )

    assert loadout.loadout_show_payload(Resolution(resolved, (warn,)), ("clash",)) == {
        "ok": True,
        "resolved": {
            "name": "a",
            "layer": "shared",
            "agent": "claude",
            "values": {"agent": "claude", "model": "m", "plugins": ["x@m"]},
            "sources": {
                "agent": {"kind": "file", "file": "a.md", "layer": "shared", "parent": None},
                "model": {"kind": "override", "file": None, "layer": None, "parent": None},
                "plugins": {"kind": "file", "file": "a.md", "layer": "shared", "parent": None},
            },
            "entry_sources": {"plugins": {"x@m": {"kind": "parent", "file": "b.md", "layer": "local", "parent": "b"}}},
            "content_hash": "h",
            "findings": [{"severity": "warning", "message": "w", "file": str(_SHARED)}],
        },
        "findings": [{"severity": "warning", "message": "w", "file": str(_SHARED)}],
        "rendering_warnings": ["clash"],
    }


def test_launch_material_payload_shape() -> None:
    material = LaunchMaterial(
        ("--model", "m", "go"),
        ("/p",),
        {"outputStyle": "terse", "env": {"A": "b"}},
        {},
        ("clash",),
    )

    assert loadout.launch_material_payload(material) == {
        "args": ["--model", "m", "go"],
        "plugin_dirs": ["/p"],
        "settings": {"outputStyle": "terse", "env": {"A": "b"}},
        "env": {},
        "warnings": ["clash"],
    }


def test_a_failed_resolution_projects_ok_false_and_its_findings() -> None:
    error = Finding("error", "no loadout named 'x'", _SHARED)

    assert loadout.loadout_show_payload(Resolution(None, (error,))) == {
        "ok": False,
        "resolved": None,
        "findings": [{"severity": "error", "message": "no loadout named 'x'", "file": str(_SHARED)}],
        "rendering_warnings": [],
    }


def test_an_empty_listing_projects_empty_lists() -> None:
    assert loadout.loadout_list_payload(LoadoutListing()) == {"loadouts": [], "findings": []}


def test_loadout_validate_payload_shape() -> None:
    error = Finding("error", "unknown agent 'x'", _SHARED)
    warn = Finding("warning", "the body is not sent to the agent", _LOCAL)

    assert loadout.loadout_validate_payload((error, warn)) == {
        "ok": False,
        "errors": 1,
        "warnings": 1,
        "findings": [
            {"severity": "error", "message": "unknown agent 'x'", "file": str(_SHARED)},
            {"severity": "warning", "message": "the body is not sent to the agent", "file": str(_LOCAL)},
        ],
    }
    assert loadout.loadout_validate_payload(()) == {"ok": True, "errors": 0, "warnings": 0, "findings": []}
    assert loadout.loadout_validate_payload((warn,))["ok"] is True


def test_loadout_resolve_payload_keeps_the_material_parts_apart_from_the_resolved_values() -> None:
    from loadouts_io import LaunchMaterial, ResolvedLoadout, Source

    file = Source("file", file="a.md", layer="shared")
    resolved = ResolvedLoadout("a", "shared", "claude", {"agent": "claude"}, {"agent": file}, {}, (), (), "f" * 64)
    material = LaunchMaterial(("--model", "m"), ("/p",), {"outputStyle": "x"}, {"K": "v"}, ("w",))

    payload = loadout.loadout_resolve_payload(resolved, material, restored=True)

    assert payload == {
        "snapshot_hash": "f" * 64,
        "restored": True,
        "launch": {
            "args": ["--model", "m"],
            "plugin_dirs": ["/p"],
            "settings": {"outputStyle": "x"},
            "env": {"K": "v"},
            "warnings": ["w"],
        },
        "resolved": loadout.resolved_loadout_payload(resolved),
    }


def test_loadout_resolve_refusal_payload_carries_the_findings() -> None:
    error = Finding("error", "no loadout named 'x'", _SHARED)

    assert loadout.loadout_resolve_refusal_payload((error,)) == {
        "ok": False,
        "findings": [{"severity": "error", "message": "no loadout named 'x'", "file": str(_SHARED)}],
    }


def test_launch_preview_payload_shape_masks_every_env_value_and_keeps_the_names() -> None:
    payload = loadout.loadout_launch_preview_payload(
        program="claude",
        args=["--model", "m", "--settings", "/s.json", "go"],
        settings={"outputStyle": "x", "env": {"A": "marker-a", "B": "marker-b"}},
        env_names=["Z"],
        warnings=["w"],
        snapshot_hash="f" * 64,
        folder="/work",
    )

    assert payload == {
        "ok": True,
        "program": "claude",
        "args": ["--model", "m", "--settings", "/s.json", "go"],
        "settings": {"outputStyle": "x", "env": {"A": "<set>", "B": "<set>"}},
        "env": {"Z": "<set>"},
        "warnings": ["w"],
        "snapshot_hash": "f" * 64,
        "folder": "/work",
    }
    assert "marker" not in json.dumps(payload)


def test_launch_preview_payload_defaults_to_no_folder_and_empty_parts() -> None:
    payload = loadout.loadout_launch_preview_payload(
        program="codex", args=[], settings={}, env_names=[], warnings=[], snapshot_hash="a" * 64
    )
    assert payload["folder"] is None
    assert payload["settings"] == {}
    assert payload["env"] == {}


def test_tab_payload_carries_the_handle_the_folder_the_title_and_the_warnings() -> None:
    payload = loadout.loadout_tab_payload(
        handle="term_1", folder="/work", title="Reviewer", snapshot_hash="f" * 64, warnings=["w"]
    )

    assert payload == {
        "ok": True,
        "handle": "term_1",
        "folder": "/work",
        "title": "Reviewer",
        "snapshot_hash": "f" * 64,
        "warnings": ["w"],
    }


def test_resolved_payload_masks_env_values_but_keeps_the_names() -> None:
    file = Source("file", file="a.md", layer="shared")
    resolved = ResolvedLoadout(
        "a",
        "shared",
        "claude",
        {"agent": "claude", "env": {"TOKEN": "s3cret", "N": 3}},
        {"agent": file, "env": file},
        {"env": {"TOKEN": file, "N": file}},
        (),
        (),
        "f" * 64,
    )

    payload = loadout.resolved_loadout_payload(resolved)

    values = payload["values"]
    assert isinstance(values, dict)
    assert values["env"] == {"TOKEN": "<set>", "N": "<set>"}
    assert "s3cret" not in repr(payload)
    assert resolved.values["env"] == {"TOKEN": "s3cret", "N": 3}


def test_resolved_payload_values_are_plain_json_data() -> None:
    import datetime
    import json

    file = Source("file", file="a.md", layer="shared")
    resolved = ResolvedLoadout(
        "a",
        "shared",
        "claude",
        {"agent": "claude", "settings": {1: "x", "d": datetime.date(2024, 1, 1)}},
        {"agent": file},
        {},
        (),
        (),
        "f" * 64,
    )

    payload = loadout.resolved_loadout_payload(resolved)

    assert json.loads(json.dumps(payload))["values"]["settings"] == {"1": "x", "d": "2024-01-01"}
