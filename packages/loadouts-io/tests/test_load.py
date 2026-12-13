"""Loading a loadouts folder: layers, names, display fields and findings."""

from __future__ import annotations

from pathlib import Path

from loadout_files import loadout, write
from loadouts_io import load_loadouts


def messages(findings) -> list[str]:
    return [f.message for f in findings]


def test_a_shared_loadout_is_listed_with_its_display_fields_and_agent(tmp_path: Path):
    path = loadout(
        tmp_path,
        "reviewer.md",
        "agent: claude",
        "label: Reviewer",
        "description: Reviews a change",
        "icon: eye",
        "color: blue",
    )

    listing = load_loadouts(tmp_path)

    assert [item.name for item in listing.loadouts] == ["reviewer"]
    item = listing.loadouts[0]
    assert item.layer == "shared"
    assert item.agent == "claude"
    assert (item.label, item.description, item.icon, item.color) == ("Reviewer", "Reviews a change", "eye", "blue")
    assert item.path == path
    assert item.findings == ()
    assert listing.findings == ()


def test_a_missing_folder_is_an_empty_listing(tmp_path: Path):
    listing = load_loadouts(tmp_path / "nope")

    assert listing.loadouts == ()
    assert listing.findings == ()


def test_the_local_file_replaces_the_shared_loadout_as_a_whole(tmp_path: Path):
    loadout(tmp_path, "reviewer.md", "agent: claude", "label: Team reviewer", "icon: eye")
    local = loadout(tmp_path, "reviewer.local.md", "agent: codex", "label: My reviewer")

    listing = load_loadouts(tmp_path)

    assert [item.name for item in listing.loadouts] == ["reviewer"]
    item = listing.loadouts[0]
    assert item.layer == "local"
    assert item.path == local
    assert item.agent == "codex"
    assert item.label == "My reviewer"
    assert item.icon is None  # nothing is merged from the shared file
    assert item.local_only is False
    assert item.shadowed is not None
    assert item.shadowed.layer == "shared"
    assert item.shadowed.label == "Team reviewer"


def test_a_local_file_with_no_shared_counterpart_is_local_only(tmp_path: Path):
    loadout(tmp_path, "mine.local.md", "agent: claude")

    item = load_loadouts(tmp_path).loadouts[0]

    assert (item.name, item.layer, item.local_only, item.shadowed) == ("mine", "local", True, None)


def test_a_shared_loadout_is_not_local_only(tmp_path: Path):
    loadout(tmp_path, "team.md", "agent: claude")

    assert load_loadouts(tmp_path).loadouts[0].local_only is False


def test_listings_are_sorted_by_name_and_found_by_name(tmp_path: Path):
    for name in ("zed", "alpha", "mid-2"):
        loadout(tmp_path, f"{name}.md", "agent: claude")

    listing = load_loadouts(tmp_path)

    assert [item.name for item in listing.loadouts] == ["alpha", "mid-2", "zed"]
    assert listing.get("mid-2") is listing.loadouts[1]
    assert listing.get("absent") is None


def test_other_md_files_are_skipped_with_a_warning_and_non_markdown_is_ignored(tmp_path: Path):
    loadout(tmp_path, "ok.md", "agent: claude")
    loadout(tmp_path, "Bad_Name.md", "agent: claude")
    loadout(tmp_path, "two.local.local.md", "agent: claude")
    loadout(tmp_path, ".local.md", "agent: claude")
    write(tmp_path, "notes.txt", "hello")
    (tmp_path / "sub.md").mkdir()

    listing = load_loadouts(tmp_path)

    assert [item.name for item in listing.loadouts] == ["ok"]
    skipped = sorted(f.file.name for f in listing.findings)
    assert skipped == [".local.md", "Bad_Name.md", "two.local.local.md"]
    assert {f.severity for f in listing.findings} == {"warning"}
    assert all("name" in f.message for f in listing.findings)


def test_malformed_frontmatter_is_an_error_and_the_loadout_is_still_listed(tmp_path: Path):
    write(tmp_path, "broken.md", "---\nagent: [claude\n---\n")
    write(tmp_path, "plain.md", "no frontmatter at all\n")
    write(tmp_path, "unclosed.md", "---\nagent: claude\n")
    write(tmp_path, "scalar.md", "---\njust text\n---\n")
    write(tmp_path, "dupe.md", "---\nagent: claude\nagent: codex\n---\n")
    (tmp_path / "binary.md").write_bytes(b"---\nagent: \xff\n---\n")

    listing = load_loadouts(tmp_path)

    assert [item.name for item in listing.loadouts] == ["binary", "broken", "dupe", "plain", "scalar", "unclosed"]
    for item in listing.loadouts:
        errors = [f for f in item.findings if f.severity == "error"]
        assert errors, item.name
        assert errors[0].file == item.path
        assert item.agent is None
        assert "frontmatter" in errors[0].message or "UTF-8" in errors[0].message


def test_an_unknown_field_is_an_error_naming_the_field(tmp_path: Path):
    loadout(tmp_path, "odd.md", "agent: claude", "flavour: mint")

    item = load_loadouts(tmp_path).loadouts[0]

    assert [(f.severity, f.file) for f in item.findings] == [("error", item.path)]
    assert "flavour" in item.findings[0].message
    assert item.agent == "claude"  # known fields still come through


def test_extends_and_replace_are_known_fields_kept_as_read(tmp_path: Path):
    loadout(tmp_path, "base.md", "agent: claude")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base", "replace: [plugins]")

    item = load_loadouts(tmp_path).get("child")

    assert item is not None
    assert item.findings == ()
    assert item.fields["extends"] == "base"
    assert item.fields["replace"] == ["plugins"]


def test_every_documented_field_is_known(tmp_path: Path):
    loadout(
        tmp_path,
        "full.md",
        "agent: claude",
        "model: some-model",
        "effort: high",
        "output_style: terse",
        "plugins: [a@b]",
        "disable_plugins: [c@d]",
        "disable_skills: [s]",
        "context_scripts: [x.sh]",
        "initial_prompt: go",
        "permission_mode: plan",
        "env: {A: b}",
        "settings: {k: v}",
        "label: L",
        "description: D",
        "icon: i",
        "color: c",
    )

    item = load_loadouts(tmp_path).loadouts[0]

    assert item.findings == ()
    assert item.fields["model"] == "some-model"
    assert item.fields["env"] == {"A": "b"}


def test_a_missing_or_unknown_agent_is_an_error(tmp_path: Path):
    loadout(tmp_path, "none.md", "label: x")
    loadout(tmp_path, "gemini.md", "agent: gemini")
    loadout(tmp_path, "listy.md", "agent: [claude]")
    loadout(tmp_path, "nully.md", "agent:")

    listing = load_loadouts(tmp_path)

    for name in ("none", "gemini", "listy", "nully"):
        item = listing.get(name)
        assert item is not None
        assert item.agent is None
        assert [f.severity for f in item.findings] == ["error"], name
        assert "agent" in item.findings[0].message
    assert "claude" in listing.get("gemini").findings[0].message  # type: ignore[union-attr]
    assert "codex" in listing.get("gemini").findings[0].message  # type: ignore[union-attr]


def test_a_non_empty_body_is_a_warning_and_a_blank_one_is_not(tmp_path: Path):
    loadout(tmp_path, "chatty.md", "agent: claude", body="\nSome prose.\n")
    loadout(tmp_path, "quiet.md", "agent: claude", body="\n\n  \n")

    listing = load_loadouts(tmp_path)

    chatty = listing.get("chatty")
    assert chatty is not None
    assert [f.severity for f in chatty.findings] == ["warning"]
    assert "body" in chatty.findings[0].message
    assert chatty.agent == "claude"
    assert listing.get("quiet").findings == ()  # type: ignore[union-attr]


def test_crlf_files_and_a_byte_order_mark_load(tmp_path: Path):
    (tmp_path / "win.md").write_bytes(b"\xef\xbb\xbf---\r\nagent: claude\r\nlabel: Win\r\n---\r\n")

    item = load_loadouts(tmp_path).loadouts[0]

    assert (item.agent, item.label, item.findings) == ("claude", "Win", ())


def test_display_fields_that_are_not_text_are_left_unset(tmp_path: Path):
    loadout(tmp_path, "odd.md", "agent: claude", "label: [a]", "icon: 3")

    item = load_loadouts(tmp_path).loadouts[0]

    assert (item.label, item.icon) == (None, None)


def test_has_errors_is_true_only_for_error_findings(tmp_path: Path):
    loadout(tmp_path, "warned.md", "agent: claude", body="prose")
    loadout(tmp_path, "failed.md", "agent: gemini")

    listing = load_loadouts(tmp_path)

    assert listing.get("warned").has_errors is False  # type: ignore[union-attr]
    assert listing.get("failed").has_errors is True  # type: ignore[union-attr]


def test_the_directory_is_an_argument_as_a_string_too(tmp_path: Path):
    loadout(tmp_path, "a.md", "agent: claude")

    assert [i.name for i in load_loadouts(str(tmp_path)).loadouts] == ["a"]


def test_an_unreadable_loadout_is_an_error_not_a_raise(tmp_path: Path):
    path = loadout(tmp_path, "a.md", "agent: claude")
    path.unlink()
    path.mkdir()  # a directory named like a file is skipped, not read
    (tmp_path / "dangling.md").symlink_to(tmp_path / "missing-target")

    listing = load_loadouts(tmp_path)

    dangling = listing.get("dangling")
    assert dangling is not None
    assert [f.severity for f in dangling.findings] == ["error"]
    assert listing.get("a") is None
