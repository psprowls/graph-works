import re
from pathlib import Path

import pytest
from code_wiki_okf.config import ConfigError, RepoConfig, StateGateConfig, load_config


def _write(root: Path, text: str) -> None:
    (root / "workspace.yaml").write_text(text, encoding="utf-8")


def test_load_config_good_file(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "version: 1\n"
        "repositories:\n"
        "  agent-workspace:\n"
        "    path: ../../agent-workspace\n"
        "    ignore:\n"
        '      - "packages/*/tests/fixtures/**"\n'
        "ignore:\n"
        '  - "*.lock"\n'
        "state_gate:\n"
        "  enabled: true\n"
        "  branches: [main]\n",
    )
    config = load_config(tmp_path, graph_dir="../graphs/code")
    assert config.graph_dir == (tmp_path / "../graphs/code").resolve()
    assert config.repos == (
        RepoConfig(
            name="agent-workspace",
            path=(tmp_path / "../../agent-workspace").resolve(),
            ignore=("*.lock", "packages/*/tests/fixtures/**"),
        ),
    )
    assert config.state_gate == StateGateConfig(enabled=True, branches=("main",))


def test_load_config_state_gate_defaults_when_absent(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\n")
    config = load_config(tmp_path, graph_dir="../graphs/code")
    assert config.state_gate == StateGateConfig(enabled=True, branches=("main",))


def test_load_config_ignores_unknown_top_level_keys(tmp_path: Path) -> None:
    """An unrelated top-level key (`roles`, `version`, ...) is not this
    reader's business -- the manifest catalog owns top-level validation."""
    _write(tmp_path, "version: 1\nroles:\n  librarian:\n    model_id: x\n")
    config = load_config(tmp_path, graph_dir="../graphs/code")
    assert config.repos == ()


def test_load_config_repo_missing_path_raises(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\nrepositories:\n  agent-workspace: {}\n")
    with pytest.raises(ConfigError, match="path"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_not_valid_yaml_raises(tmp_path: Path) -> None:
    _write(tmp_path, "version: [unclosed\n")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_graph_dir_tilde_expands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    _write(tmp_path, "version: 1\n")
    config = load_config(tmp_path, graph_dir="~/graphs/code")
    assert config.graph_dir == (tmp_path / "graphs/code")


def test_load_config_missing_file_propagates_os_error(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_repo_entry_not_mapping_raises(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\nrepositories:\n  agent-workspace: 123\n")
    with pytest.raises(ConfigError, match="must be a mapping"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_repo_path_anchors_at_config_path_parent_not_bundle_root(tmp_path: Path) -> None:
    """When `config_path` names a file outside `bundle_root`, a declared
    repo's relative `path` resolves against *that file's* directory, not
    `bundle_root` -- the directory `workspace.yaml` was actually read from."""
    config_dir = tmp_path / "deep" / "config"
    config_dir.mkdir(parents=True)
    manifest_path = config_dir / "workspace.yaml"
    manifest_path.write_text(
        "version: 1\nrepositories:\n  sibling:\n    path: ../repo\n",
        encoding="utf-8",
    )
    bundle_root = tmp_path / "bundle"
    bundle_root.mkdir()

    config = load_config(bundle_root, config_path=manifest_path, graph_dir="../graphs/code")

    assert config.repos[0].path == (config_dir / "../repo").resolve()
    assert config.repos[0].path != (bundle_root / "../repo").resolve()


def test_load_config_state_gate_not_mapping_raises(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\nstate_gate: hello\n")
    with pytest.raises(ConfigError, match="must be a mapping"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_global_ignore_not_list_raises(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\nignore: hello\n")
    with pytest.raises(ConfigError, match="must be a list of strings"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_repo_ignore_not_list_raises(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "version: 1\nrepositories:\n  agent-workspace:\n    path: ../../agent-workspace\n    ignore: 123\n",
    )
    with pytest.raises(ConfigError, match="must be a list of strings"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_repo_unknown_key_raises(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "version: 1\nrepositories:\n  agent-workspace:\n    path: ../../agent-workspace\n    bogus: 1\n",
    )
    with pytest.raises(ConfigError, match="bogus"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_accepts_a_checkout_key(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "repositories:\n  demo:\n    path: okf/repositories/demo/references/git\n"
        "    checkout: .gw/worktrees/demo/main\n",
    )
    config = load_config(tmp_path, graph_dir=tmp_path / ".graph")
    assert [repo.name for repo in config.repos] == ["demo"]


@pytest.mark.parametrize("value", ['""', "   ", "3", "[]"])
def test_load_config_rejects_a_blank_or_non_string_checkout(tmp_path: Path, value: str) -> None:
    _write(tmp_path, f"repositories:\n  demo:\n    path: x\n    checkout: {value}\n")
    with pytest.raises(ConfigError, match=r"repositories\.demo\.checkout"):
        load_config(tmp_path, graph_dir=tmp_path / ".graph")


def test_load_config_state_gate_unknown_key_raises(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\nstate_gate:\n  bogus: 1\n")
    with pytest.raises(ConfigError, match="bogus"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_state_gate_enabled_not_bool_raises(tmp_path: Path) -> None:
    _write(tmp_path, 'version: 1\nstate_gate:\n  enabled: "yes"\n')
    with pytest.raises(ConfigError, match="must be a boolean"):
        load_config(tmp_path, graph_dir="../graphs/code")


def test_load_config_state_gate_empty_branches_is_valid(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\nstate_gate:\n  branches: []\n")
    config = load_config(tmp_path, graph_dir="../graphs/code")
    assert config.state_gate == StateGateConfig(enabled=True, branches=())


def test_declarations_dir_defaults_to_the_bundle_root(tmp_path: Path) -> None:
    """The default is today's layout: a bundle describes itself, and the
    question of relocating declarations does not arise until someone opts in."""
    _write(tmp_path, "version: 1\n")
    config = load_config(tmp_path, graph_dir="../graphs/code")
    assert config.declarations_dir == tmp_path


def test_declarations_dir_resolves_relative_to_the_bundle_root(tmp_path: Path) -> None:
    """Resolved exactly as `graph_dir` is -- one rule for every path key."""
    _write(tmp_path, "version: 1\n")
    config = load_config(tmp_path, graph_dir="../graphs/code", declarations_dir="../shared-declarations")
    assert config.declarations_dir == (tmp_path / ".." / "shared-declarations").resolve()


def test_declarations_dir_accepts_an_absolute_path(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    _write(tmp_path, "version: 1\n")
    config = load_config(tmp_path, graph_dir="../graphs/code", declarations_dir=elsewhere)
    assert config.declarations_dir == elsewhere


def test_declarations_dir_tilde_expands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    _write(tmp_path, "version: 1\n")
    config = load_config(tmp_path, graph_dir="../graphs/code", declarations_dir="~/shared-declarations")
    assert config.declarations_dir == (tmp_path / "shared-declarations")


def test_a_blank_declarations_dir_is_a_config_error(tmp_path: Path) -> None:
    """Present-but-empty is a typo, not a request for the default."""
    _write(tmp_path, "version: 1\n")
    with pytest.raises(ConfigError, match="declarations_dir"):
        load_config(tmp_path, graph_dir="../graphs/code", declarations_dir="  ")


def test_a_blank_graph_dir_is_a_config_error(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\n")
    with pytest.raises(ConfigError, match="graph_dir"):
        load_config(tmp_path, graph_dir="   ")


def test_load_config_config_path_reads_from_the_given_file(tmp_path: Path) -> None:
    """`config_path=` overrides where the document is read from; `bundle_root`
    still resolves every path inside it."""
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()
    config_path = other_dir / "workspace.yaml"
    config_path.write_text("version: 1\n", encoding="utf-8")

    config = load_config(tmp_path, config_path=config_path, graph_dir="../graphs/code")

    assert config.graph_dir == (tmp_path / "../graphs/code").resolve()


def test_load_config_config_path_none_preserves_the_bundle_root_default(tmp_path: Path) -> None:
    _write(tmp_path, "version: 1\n")
    assert load_config(tmp_path, config_path=None, graph_dir="../graphs/code") == load_config(
        tmp_path, graph_dir="../graphs/code"
    )


def test_load_config_config_path_propagates_oserror_for_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        load_config(tmp_path, config_path=tmp_path / "nowhere" / "workspace.yaml", graph_dir="../graphs/code")


def test_load_config_config_path_error_messages_name_the_actual_file(tmp_path: Path) -> None:
    """`name` must track the file actually read, not the hardcoded default --
    a ConfigError from a custom-named config_path should name that file."""
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()
    config_path = other_dir / "custom-name.yaml"
    config_path.write_text("state_gate: hello\n", encoding="utf-8")  # malformed state_gate

    with pytest.raises(ConfigError, match=re.escape("custom-name.yaml")):
        load_config(tmp_path, config_path=config_path, graph_dir="../graphs/code")


def test_config_from_mapping_validates_without_touching_the_filesystem(tmp_path: Path) -> None:
    from code_wiki_okf.config import config_from_mapping

    config = config_from_mapping(
        {"repositories": {"gw": {"path": "../code"}}, "ignore": ["tmp/**"]},
        anchor=tmp_path / "anchor",
        bundle_root=tmp_path / "bundle",
        graph_dir=tmp_path / "cache",
        declarations_dir=tmp_path / "declarations",
    )

    assert config.graph_dir == tmp_path / "cache"
    assert config.declarations_dir == tmp_path / "declarations"
    assert [repo.name for repo in config.repos] == ["gw"]
    # ADR-0041: a relative repo path anchors on `anchor`, not `bundle_root`.
    assert config.repos[0].path == (tmp_path / "anchor" / "../code").resolve()
    assert config.repos[0].ignore == ("tmp/**",)


def test_config_from_mapping_quotes_source_in_its_refusals(tmp_path: Path) -> None:
    from code_wiki_okf.config import ConfigError, config_from_mapping

    with pytest.raises(ConfigError, match=r"^my-manifest\.yaml: "):
        config_from_mapping(
            {"repositories": "not a mapping"},
            anchor=tmp_path,
            bundle_root=tmp_path,
            graph_dir=tmp_path,
            source="my-manifest.yaml",
        )


def test_config_from_mapping_defaults_declarations_dir_to_bundle_root(tmp_path: Path) -> None:
    from code_wiki_okf.config import config_from_mapping

    config = config_from_mapping({}, anchor=tmp_path, bundle_root=tmp_path / "bundle", graph_dir=tmp_path / "cache")
    assert config.declarations_dir == tmp_path / "bundle"


def test_config_from_mapping_defaults_the_state_gate(tmp_path: Path) -> None:
    from code_wiki_okf.config import config_from_mapping

    gate = config_from_mapping({}, anchor=tmp_path, bundle_root=tmp_path, graph_dir=tmp_path).state_gate
    assert gate.enabled is True
    assert gate.branches == ("main",)


def test_load_config_and_config_from_mapping_agree(tmp_path: Path) -> None:
    """One validator, two entry points: the file reader must add nothing."""
    import yaml
    from code_wiki_okf.config import config_from_mapping, load_config

    bundle_root = tmp_path / "bundle"
    bundle_root.mkdir()
    manifest = tmp_path / "workspace.yaml"
    content = {
        "version": 1,
        "repositories": {"gw": {"path": "../code", "ignore": ["build/**"]}},
        "ignore": ["tmp/**"],
        "state_gate": {"enabled": False, "branches": ["main", "release"]},
    }
    manifest.write_text(yaml.safe_dump(content, sort_keys=False), encoding="utf-8", newline="")

    from_file = load_config(bundle_root, config_path=manifest, graph_dir=tmp_path / "cache")
    from_mapping = config_from_mapping(
        content,
        anchor=manifest.parent,
        bundle_root=bundle_root,
        graph_dir=tmp_path / "cache",
        source=manifest.name,
    )
    assert from_file == from_mapping


@pytest.mark.parametrize("repo_name", ["index", "Index", "INDEX"])
def test_load_config_refuses_a_repository_named_index(tmp_path: Path, repo_name: str) -> None:
    _write(tmp_path, f"version: 1\nrepositories:\n  {repo_name}:\n    path: ../x\n")
    with pytest.raises(ConfigError, match=re.escape(f"`repositories.{repo_name}`")) as excinfo:
        load_config(tmp_path, graph_dir="../graphs/code")
    assert "code-graph/index.md" in str(excinfo.value)


@pytest.mark.parametrize("repo_name", ["indexer", "my-index", "index2"])
def test_load_config_accepts_names_that_merely_contain_index(tmp_path: Path, repo_name: str) -> None:
    _write(tmp_path, f"version: 1\nrepositories:\n  {repo_name}:\n    path: ../x\n")
    config = load_config(tmp_path, graph_dir="../graphs/code")
    assert tuple(repo.name for repo in config.repos) == (repo_name,)


def test_a_repository_gate_block_is_accepted_and_ignored(tmp_path: Path) -> None:
    from code_wiki_okf.config import config_from_mapping

    config = config_from_mapping(
        {"repositories": {"code": {"path": ".", "gate": {"full": "make check"}}}},
        anchor=tmp_path,
        bundle_root=tmp_path / "okf",
        graph_dir=tmp_path / "g",
        declarations_dir=tmp_path / ".gw",
        source="workspace.yaml",
    )
    assert [entry.name for entry in config.repos] == ["code"]


def test_a_non_mapping_repository_gate_is_refused(tmp_path: Path) -> None:
    from code_wiki_okf.config import config_from_mapping

    with pytest.raises(ConfigError, match=r"repositories\.code\.gate"):
        config_from_mapping(
            {"repositories": {"code": {"path": ".", "gate": "make check"}}},
            anchor=tmp_path,
            bundle_root=tmp_path / "okf",
            graph_dir=tmp_path / "g",
            declarations_dir=tmp_path / ".gw",
            source="workspace.yaml",
        )


def test_load_config_repo_worktree_block_is_allowed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "version: 1\nrepositories:\n  agent-workspace:\n    path: ../../agent-workspace\n"
        "    worktree:\n      setup:\n      - ./setup\n",
    )
    assert [repo.name for repo in load_config(tmp_path, graph_dir="../graphs/code").repos] == ["agent-workspace"]


def test_a_non_mapping_repository_worktree_is_refused(tmp_path: Path) -> None:
    from code_wiki_okf.config import config_from_mapping

    with pytest.raises(ConfigError, match=r"`repositories\.code\.worktree` must be a mapping"):
        config_from_mapping(
            {"repositories": {"code": {"path": ".", "worktree": "./setup"}}},
            anchor=tmp_path,
            bundle_root=tmp_path / "okf",
            graph_dir=tmp_path / "g",
            declarations_dir=tmp_path / ".gw",
            source="workspace.yaml",
        )


def test_load_config_repo_finish_block_is_allowed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "version: 1\nrepositories:\n  agent-workspace:\n    path: ../../agent-workspace\n"
        "    finish:\n      strategy: merge\n",
    )
    assert [repo.name for repo in load_config(tmp_path, graph_dir="../graphs/code").repos] == ["agent-workspace"]
