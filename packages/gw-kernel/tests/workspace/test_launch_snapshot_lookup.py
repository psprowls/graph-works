"""Finding a launch snapshot to resume: by name (latest saved) or by the start of its hash; never writing."""

from __future__ import annotations

import json
import os
from pathlib import Path

from gw_kernel.workspace.launch_snapshots import (
    latest_launch_snapshot,
    list_launch_snapshots,
    match_snapshot_prefix,
    snapshots_dir,
    unique_prefix,
    write_launch_snapshot,
)
from gw_kernel.workspace.layout import WorkspaceLayout, layout_for
from gw_kernel.workspace.loadouts import run_loadout_find_snapshot, run_loadout_show
from loadouts_io import ResolvedLoadout


def _loadout(root: Path, name: str, *lines: str) -> None:
    folder = root / "loadouts"
    folder.mkdir(exist_ok=True)
    front = "".join(f"{line}\n" for line in lines)
    (folder / f"{name}.md").write_text(f"---\nagent: claude\n{front}---\n", encoding="utf-8", newline="\n")


def _snapshot(layout: WorkspaceLayout, name: str, *lines: str, saved: int | None = None) -> ResolvedLoadout:
    _loadout(layout.root, name, *lines)
    resolved = run_loadout_show(layout, name).resolved
    assert resolved is not None
    path = write_launch_snapshot(layout, resolved)
    if saved is not None:
        os.utime(path, ns=(saved, saved))
    return resolved


def test_the_listing_holds_every_snapshot_and_skips_what_is_not_one(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    kept = _snapshot(layout, "a", "model: x")
    folder = snapshots_dir(layout)
    (folder / "notes").mkdir()
    (folder / "settings").mkdir()
    (folder / "junk.json").write_text("{}", encoding="utf-8")
    (folder / f"{'0' * 64}.json").write_text("not json", encoding="utf-8")
    (folder / f"{'1' * 64}.json").write_text(json.dumps({"content_hash": "2" * 64}), encoding="utf-8")
    (folder / "notes.txt").write_text("x", encoding="utf-8")

    entries = list_launch_snapshots(layout)

    assert [entry.content_hash for entry in entries] == [kept.content_hash]
    assert (entries[0].name, entries[0].agent, entries[0].resolved) == ("a", "claude", kept)


def test_an_absent_cache_folder_is_an_empty_listing(tmp_path: Path) -> None:
    assert list_launch_snapshots(layout_for(tmp_path)) == []


def test_the_latest_snapshot_of_a_name_is_the_one_saved_last_whoever_launched_it(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    old = _snapshot(layout, "a", "model: old", saved=1_000_000_000)
    new = _snapshot(layout, "a", "model: new", saved=2_000_000_000)
    _snapshot(layout, "b", "model: other", saved=3_000_000_000)

    latest = latest_launch_snapshot(layout, "a")

    assert latest is not None
    assert latest.content_hash == new.content_hash != old.content_hash
    assert latest.saved_ns == 2_000_000_000
    assert latest_launch_snapshot(layout, "missing") is None


def test_relaunching_an_older_hash_makes_it_the_latest_again(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    old = _snapshot(layout, "a", "model: old", saved=1_000_000_000)
    _snapshot(layout, "a", "model: new", saved=2_000_000_000)

    write_launch_snapshot(layout, old)

    latest = latest_launch_snapshot(layout, "a")
    assert latest is not None
    assert latest.content_hash == old.content_hash


def test_a_tie_in_saved_time_is_broken_by_hash(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    first = _snapshot(layout, "a", "model: m-one", saved=5)
    second = _snapshot(layout, "a", "model: m-two", saved=5)

    latest = latest_launch_snapshot(layout, "a")

    assert latest is not None
    assert latest.content_hash == max(first.content_hash, second.content_hash)


def test_reading_snapshots_does_not_change_which_is_latest_or_their_saved_time(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    old = _snapshot(layout, "a", "model: old", saved=1_000_000_000)
    _snapshot(layout, "a", "model: new", saved=2_000_000_000)
    before = {p: p.stat().st_mtime_ns for p in snapshots_dir(layout).glob("*.json")}

    for _ in range(2):
        list_launch_snapshots(layout)
        latest_launch_snapshot(layout, "a")
        match_snapshot_prefix(layout, old.content_hash[:8])
        run_loadout_find_snapshot(layout, old.content_hash)
        run_loadout_find_snapshot(layout, "a")

    assert {p: p.stat().st_mtime_ns for p in snapshots_dir(layout).glob("*.json")} == before


def _craft(layout: WorkspaceLayout, source: ResolvedLoadout, prefix: str, fill: str) -> str:
    """Copy `source`'s snapshot under a hash that starts with `prefix`, keeping the file self-consistent."""
    fake = prefix + fill * (64 - len(prefix))
    data = json.loads((snapshots_dir(layout) / f"{source.content_hash}.json").read_text(encoding="utf-8"))
    data["content_hash"] = fake
    (snapshots_dir(layout) / f"{fake}.json").write_text(json.dumps(data), encoding="utf-8")
    return fake


def test_a_prefix_of_eight_or_more_lowercase_hex_characters_matches_by_start(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    resolved = _snapshot(layout, "a", "model: x")
    other = _snapshot(layout, "b", "model: y")

    assert [e.content_hash for e in match_snapshot_prefix(layout, resolved.content_hash)] == [resolved.content_hash]
    assert [e.content_hash for e in match_snapshot_prefix(layout, resolved.content_hash[:8])] == [resolved.content_hash]
    assert match_snapshot_prefix(layout, resolved.content_hash[:7]) == []
    assert match_snapshot_prefix(layout, resolved.content_hash[:8].upper()) == []
    assert match_snapshot_prefix(layout, "") == []
    assert other.content_hash[:8] != resolved.content_hash[:8]


def test_the_unique_prefix_is_at_least_eight_characters_and_longer_when_another_hash_shares_it(
    tmp_path: Path,
) -> None:
    layout = layout_for(tmp_path)
    resolved = _snapshot(layout, "a", "model: x")

    assert unique_prefix(layout, resolved.content_hash) == resolved.content_hash[:8]

    shared = resolved.content_hash[:11] + ("0" if resolved.content_hash[11] != "0" else "1")
    twin = _craft(layout, resolved, shared, "0")
    assert twin != resolved.content_hash
    prefix = unique_prefix(layout, resolved.content_hash)
    assert prefix == resolved.content_hash[:12]
    assert [e.content_hash for e in match_snapshot_prefix(layout, prefix)] == [resolved.content_hash]


def test_the_unique_prefix_of_an_unlisted_hash_is_eight_characters(tmp_path: Path) -> None:
    assert unique_prefix(layout_for(tmp_path), "ab" * 32) == "ab" * 4


def test_the_unique_prefix_is_the_whole_hash_when_nothing_shorter_will_do(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    resolved = _snapshot(layout, "a", "model: x")
    last = resolved.content_hash[-1]
    _craft(layout, resolved, resolved.content_hash[:-1] + ("0" if last != "0" else "1"), "0")

    assert unique_prefix(layout, resolved.content_hash) == resolved.content_hash


def test_a_name_finds_its_latest_snapshot(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _snapshot(layout, "a", "model: old", saved=1)
    new = _snapshot(layout, "a", "model: new", saved=2)

    found = run_loadout_find_snapshot(layout, "a")

    assert found.kind == "snapshot"
    assert found.entry is not None
    assert found.entry.content_hash == new.content_hash


def test_a_name_with_no_snapshot_but_a_loadout_file_is_a_name_to_resolve(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _loadout(tmp_path, "a", "model: x")

    found = run_loadout_find_snapshot(layout, "a")

    assert (found.kind, found.entry, found.name) == ("name", None, "a")


def test_a_snapshot_survives_its_loadout_file_being_deleted(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    kept = _snapshot(layout, "a", "model: x")
    (tmp_path / "loadouts" / "a.md").unlink()

    found = run_loadout_find_snapshot(layout, "a")

    assert found.kind == "snapshot"
    assert found.entry is not None
    assert found.entry.content_hash == kept.content_hash


def test_a_hash_or_the_start_of_one_finds_that_snapshot_even_after_the_file_changed(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    old = _snapshot(layout, "a", "model: old", saved=1)
    _snapshot(layout, "a", "model: new", saved=2)

    for text in (old.content_hash, old.content_hash[:8], old.content_hash[:20]):
        found = run_loadout_find_snapshot(layout, text)
        assert found.kind == "snapshot"
        assert found.entry is not None
        assert found.entry.content_hash == old.content_hash


def test_a_name_wins_over_a_hash_start(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    resolved = _snapshot(layout, "a", "model: x")
    name = resolved.content_hash[:8]
    _loadout(tmp_path, name, "model: z")

    found = run_loadout_find_snapshot(layout, name)

    assert (found.kind, found.name) == ("name", name)


def test_a_start_shared_by_two_snapshots_is_ambiguous_and_lists_both(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    resolved = _snapshot(layout, "a", "model: x")
    twin = _craft(layout, resolved, resolved.content_hash[:10] + "ff", "0")

    found = run_loadout_find_snapshot(layout, resolved.content_hash[:10])

    assert found.kind == "ambiguous"
    assert {entry.content_hash for entry in found.matches} == {resolved.content_hash, twin}


def test_a_hash_with_no_snapshot_and_a_text_that_is_neither_are_missing(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _snapshot(layout, "a", "model: x")

    assert run_loadout_find_snapshot(layout, "f" * 64).kind == "missing"
    assert run_loadout_find_snapshot(layout, "nobody").kind == "missing"
    assert run_loadout_find_snapshot(layout, "abc").kind == "missing"
