"""Contract-test inputs for `gw_wire.loadout`: every `None` / non-`None` branch."""

from __future__ import annotations

from collections.abc import Callable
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

_PATH = Path("loadouts/a.md")
_FINDING = Finding("error", "missing field `agent`", _PATH)

_FILE = Source("file", file="a.md", layer="shared")
_RESOLVED = ResolvedLoadout(
    name="a",
    layer="shared",
    agent="claude",
    values={"agent": "claude", "plugins": ["x@m"], "env": {"A": "1"}},
    sources={"agent": _FILE, "plugins": _FILE, "env": Source("parent", "b.md", "local", "b")},
    entry_sources={"plugins": {"x@m": _FILE}, "env": {"A": Source("override")}},
    plugins=(PluginEntry("ref", "x@m"),),
    findings=(_FINDING,),
    content_hash="0" * 64,
)

LOADOUT: dict[str, tuple[Callable[[], object], ...]] = {
    "loadout.source_payload": (
        lambda: loadout.source_payload(_FILE),
        lambda: loadout.source_payload(Source("override")),
    ),
    "loadout.resolved_loadout_payload": (lambda: loadout.resolved_loadout_payload(_RESOLVED),),
    "loadout.loadout_show_payload": (
        lambda: loadout.loadout_show_payload(Resolution(_RESOLVED, (_FINDING,))),
        lambda: loadout.loadout_show_payload(Resolution(None, (_FINDING,))),
    ),
    "loadout.finding_payload": (lambda: loadout.finding_payload(_FINDING),),
    "loadout.loadout_list_payload": (
        lambda: loadout.loadout_list_payload(LoadoutListing()),
        lambda: loadout.loadout_list_payload(
            LoadoutListing(
                (
                    Loadout("a", "shared", _PATH, "claude", "A", "d", "i", "c"),
                    Loadout("b", "local", _PATH, findings=(_FINDING,)),
                ),
                (_FINDING,),
            )
        ),
    ),
    "loadout.launch_material_payload": (
        lambda: loadout.launch_material_payload(LaunchMaterial()),
        lambda: loadout.launch_material_payload(
            LaunchMaterial(("--model", "m"), ("/p",), {"outputStyle": "terse"}, {"A": "b"}, ("w",))
        ),
    ),
    "loadout.loadout_launch_preview_payload": (
        lambda: loadout.loadout_launch_preview_payload(
            program="claude", args=[], settings={}, env_names=[], warnings=[], snapshot_hash="0" * 64
        ),
        lambda: loadout.loadout_launch_preview_payload(
            program="claude",
            args=["--model", "m"],
            settings={"env": {"A": "x"}},
            env_names=["B"],
            warnings=["w"],
            snapshot_hash="0" * 64,
            folder="/work",
        ),
    ),
    "loadout.loadout_tab_payload": (
        lambda: loadout.loadout_tab_payload(
            handle="term_1", folder="/work", title="a", snapshot_hash="0" * 64, warnings=[]
        ),
        lambda: loadout.loadout_tab_payload(
            handle="term_2", folder="/work", title="b", snapshot_hash="0" * 64, warnings=["w"]
        ),
    ),
    "loadout.loadout_resolve_payload": (
        lambda: loadout.loadout_resolve_payload(_RESOLVED, LaunchMaterial(), restored=False),
        lambda: loadout.loadout_resolve_payload(
            _RESOLVED, LaunchMaterial(("--model", "m"), warnings=("w",)), restored=True
        ),
    ),
    "loadout.loadout_resolve_refusal_payload": (
        lambda: loadout.loadout_resolve_refusal_payload(()),
        lambda: loadout.loadout_resolve_refusal_payload((_FINDING,)),
    ),
    "loadout.loadout_validate_payload": (
        lambda: loadout.loadout_validate_payload(()),
        lambda: loadout.loadout_validate_payload((_FINDING, Finding("warning", "w", _PATH))),
    ),
}
