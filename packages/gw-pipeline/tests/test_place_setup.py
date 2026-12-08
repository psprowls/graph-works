"""Placement prepares a fresh worktree: submodules always, configured setup commands in order."""

import shlex
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from gw_pipeline import place


def _in_git_dir(name):
    return f'touch "$(git rev-parse --absolute-git-dir)/{name}"'


def _git_dir_file(env, chain, name):
    from pathlib import Path

    return Path(env.git("rev-parse", "--absolute-git-dir", cwd=chain[0].worktree)) / name


def _setup(*commands):
    return lambda repo_name: tuple(commands)


def test_setup_runs_in_order_in_the_new_worktree(place_env):
    chain = place_env.chain_for(place_env.file())
    ctx = place_env.ctx(setup=_setup("pwd > first.txt", "echo two > second.txt"))
    result = place.ensure(ctx, chain)
    assert result.ok and result.chain[0].action == "created"
    worktree = chain[0].worktree
    assert (worktree / "first.txt").read_text().strip() == str(worktree.resolve())
    assert (worktree / "second.txt").exists()


def test_failure_refuses_setup_failed_and_keeps_the_worktree(place_env):
    chain = place_env.chain_for(place_env.file())
    ctx = place_env.ctx(setup=_setup("echo boom >&2; exit 3", "touch never.txt"))
    result = place.ensure(ctx, chain)
    assert result.refusal is not None and result.refusal.kind == "setup-failed"
    assert "exit 3" in result.refusal.detail and "boom" in result.refusal.detail
    assert chain[0].worktree.is_dir() and not (chain[0].worktree / "never.txt").exists()


def test_rerun_after_failure_repeats_setup_and_clears_marker(place_env):
    chain = place_env.chain_for(place_env.file())
    assert place.ensure(place_env.ctx(setup=_setup("exit 1")), chain).refusal.kind == "setup-failed"
    ran = _in_git_dir("ran")
    result = place.ensure(place_env.ctx(setup=_setup(ran)), chain)
    assert result.ok and _git_dir_file(place_env, chain, "ran").exists()
    _git_dir_file(place_env, chain, "ran").unlink()
    again = place.ensure(place_env.ctx(setup=_setup(ran)), chain)
    assert again.ok and not _git_dir_file(place_env, chain, "ran").exists()


def test_verified_worktree_never_runs_setup(place_env):
    chain = place_env.chain_for(place_env.file())
    assert place.ensure(place_env.ctx(), chain).ok
    result = place.ensure(place_env.ctx(setup=_setup("touch ran.txt")), chain)
    assert result.ok and not (chain[0].worktree / "ran.txt").exists()


def test_verify_only_never_runs_setup_even_after_failure(place_env):
    chain = place_env.chain_for(place_env.file())
    assert place.ensure(place_env.ctx(setup=_setup("exit 1")), chain).refusal.kind == "setup-failed"
    result = place.ensure(place_env.ctx(setup=_setup("touch ran.txt")), chain, refresh=False)
    assert result.ok and not (chain[0].worktree / "ran.txt").exists()


def test_dry_run_reports_setup_without_executing(place_env):
    chain = place_env.chain_for(place_env.file())
    result = place.ensure(place_env.ctx(dry_run=True, setup=_setup("touch ran.txt")), chain)
    assert result.ok and "touch ran.txt" in (result.chain[0].detail or "")
    assert not chain[0].worktree.exists()


RECURSIVE = "git submodule update --init --recursive"


@pytest.fixture
def file_protocol(monkeypatch):
    """Local-path submodule URLs need `protocol.file.allow=always` since git 2.38."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")


def _add_submodule(env, tmp_path, name="vendor/lib"):
    upstream = tmp_path / "upstream-lib"
    upstream.mkdir()
    env.git("init", "-q", "-b", "main", cwd=upstream)
    (upstream / "lib.txt").write_text("lib\n")
    env.git("add", "lib.txt", cwd=upstream)
    env.git("-c", "user.email=u@example.test", "-c", "user.name=U", "commit", "-qm", "lib", cwd=upstream)
    env.git("submodule", "add", str(upstream), name)
    env.git("commit", "-qm", "Add submodule")
    return Path(env.git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "modules" / name


def _spy(monkeypatch):
    calls = []
    real = place._run_setup_command

    def spy(worktree, command):
        calls.append(command)
        return real(worktree, command)

    monkeypatch.setattr(place, "_run_setup_command", spy)
    return calls


def _reference(store, path="vendor/lib"):
    return f"git submodule update --init --reference {shlex.quote(str(store))} --dissociate -- {path}"


def _assert_dissociated(env, worktree, path="vendor/lib"):
    sub_git_dir = Path(env.git("rev-parse", "--absolute-git-dir", cwd=worktree / path))
    assert not (sub_git_dir / "objects/info/alternates").exists()


def _linked_checkout(env, tmp_path, name):
    """A linked worktree of the code repository with its own initialized `vendor/lib` store."""
    checkout = tmp_path / name
    env.git("worktree", "add", "-q", "-b", name, str(checkout))
    env.git("submodule", "update", "--init", cwd=checkout)
    git_dir = Path(env.git("rev-parse", "--absolute-git-dir", cwd=checkout))
    return checkout, git_dir / "modules" / "vendor/lib"


def _advance_upstream(env, tmp_path):
    upstream = tmp_path / "upstream-lib"
    (upstream / "lib.txt").write_text("lib two\n")
    env.git("-c", "user.email=u@example.test", "-c", "user.name=U", "commit", "-qam", "lib two", cwd=upstream)
    return env.git("rev-parse", "HEAD", cwd=upstream)


def _pin_without_fetching(env, sha):
    env.git("update-index", "--cacheinfo", f"160000,{sha},vendor/lib")
    env.git("commit", "-qm", "Bump submodule")


def test_gitmodules_triggers_submodule_update_first(place_env, monkeypatch):
    (place_env.repo / ".gitmodules").write_text("")
    place_env.git("add", ".gitmodules")
    place_env.git("commit", "-m", "Declare submodules")
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(setup=_setup("true")), chain)
    assert result.ok
    assert calls == [RECURSIVE, "true"]


def test_initialized_submodule_reuses_the_main_checkouts_module_store(place_env, tmp_path, file_protocol, monkeypatch):
    store = _add_submodule(place_env, tmp_path)
    assert store.is_dir()
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(setup=_setup("true")), chain)
    assert result.ok, result.refusal
    assert calls == [_reference(store), RECURSIVE, "true"]
    assert (chain[0].worktree / "vendor/lib/lib.txt").read_text() == "lib\n"
    _assert_dissociated(place_env, chain[0].worktree)


def test_a_submodule_name_containing_a_space_keeps_its_reference(place_env, tmp_path, file_protocol, monkeypatch):
    store = _add_submodule(place_env, tmp_path, name="vendor/my lib")
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), chain)
    assert result.ok, result.refusal
    assert calls == [_reference(store, shlex.quote("vendor/my lib")), RECURSIVE]
    assert (chain[0].worktree / "vendor/my lib/lib.txt").read_text() == "lib\n"
    _assert_dissociated(place_env, chain[0].worktree, "vendor/my lib")


def test_uninitialized_submodule_gets_no_reference_and_still_checks_out(
    place_env, tmp_path, file_protocol, monkeypatch
):
    store = _add_submodule(place_env, tmp_path)
    place_env.git("submodule", "deinit", "-f", "vendor/lib")
    shutil.rmtree(store)
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), chain)
    assert result.ok, result.refusal
    assert calls == [RECURSIVE]
    assert (chain[0].worktree / "vendor/lib/lib.txt").read_text() == "lib\n"


def test_dry_run_reports_the_reference_command_without_executing(place_env, tmp_path, file_protocol):
    store = _add_submodule(place_env, tmp_path)
    chain = place_env.chain_for(place_env.file())
    result = place.ensure(place_env.ctx(dry_run=True), chain)
    assert result.ok
    detail = result.chain[0].detail or ""
    assert _reference(store) in detail and RECURSIVE in detail
    assert not chain[0].worktree.exists()


def test_linked_checkouts_store_wins_when_only_it_holds_the_pinned_commit(
    place_env, tmp_path, file_protocol, monkeypatch
):
    common_store = _add_submodule(place_env, tmp_path)
    checkout, linked_store = _linked_checkout(place_env, tmp_path, "checkout")
    pinned = _advance_upstream(place_env, tmp_path)
    place_env.git("fetch", "-q", "origin", cwd=checkout / "vendor/lib")
    _pin_without_fetching(place_env, pinned)
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), chain)
    assert result.ok, result.refusal
    assert common_store != linked_store
    assert calls == [_reference(linked_store), RECURSIVE]
    assert (chain[0].worktree / "vendor/lib/lib.txt").read_text() == "lib two\n"
    _assert_dissociated(place_env, chain[0].worktree)


def test_parent_checkouts_store_is_preferred(place_env, tmp_path, file_protocol, monkeypatch):
    _add_submodule(place_env, tmp_path)
    _linked_checkout(place_env, tmp_path, "aaa")
    parent, parent_store = _linked_checkout(place_env, tmp_path, "zzz")
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), (replace(chain[0], parent_worktree=parent),))
    assert result.ok, result.refusal
    assert calls == [_reference(parent_store), RECURSIVE]


def test_common_store_precedes_other_linked_worktrees_when_the_parent_is_unplaced(place_env, tmp_path, file_protocol):
    common_store = _add_submodule(place_env, tmp_path)
    _linked_checkout(place_env, tmp_path, "aaa")
    chain = place_env.chain_for(place_env.file())
    unplaced = (replace(chain[0], parent_worktree=tmp_path / "not-placed-yet"),)
    result = place.ensure(place_env.ctx(dry_run=True), unplaced)
    assert result.ok
    assert _reference(common_store) in (result.chain[0].detail or "")


def test_no_store_holding_the_pin_falls_back_to_the_first_usable(place_env, tmp_path, file_protocol, monkeypatch):
    common_store = _add_submodule(place_env, tmp_path)
    _linked_checkout(place_env, tmp_path, "aaa")
    _pin_without_fetching(place_env, _advance_upstream(place_env, tmp_path))
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), chain)
    assert result.ok, result.refusal
    assert calls == [_reference(common_store), RECURSIVE]
    assert (chain[0].worktree / "vendor/lib/lib.txt").read_text() == "lib two\n"
    _assert_dissociated(place_env, chain[0].worktree)


def test_the_placed_worktrees_own_store_is_never_referenced(place_env, tmp_path, file_protocol, monkeypatch):
    common_store = _add_submodule(place_env, tmp_path)
    chain = place_env.chain_for(place_env.file())
    assert place.ensure(place_env.ctx(setup=_setup("exit 1")), chain).refusal.kind == "setup-failed"
    shutil.rmtree(common_store)
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), chain)
    assert result.ok, result.refusal
    assert calls == [RECURSIVE]


def test_a_shallow_store_is_never_referenced(place_env, tmp_path, file_protocol, monkeypatch):
    common_store = _add_submodule(place_env, tmp_path)
    head = place_env.git("rev-parse", "HEAD", cwd=place_env.repo / "vendor/lib")
    (common_store / "shallow").write_text(head + "\n")
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), chain)
    assert result.ok, result.refusal
    assert calls == [RECURSIVE]


def test_a_path_with_no_gitlink_gets_no_reference_command(place_env, tmp_path, file_protocol, monkeypatch):
    orphaned_store = _add_submodule(place_env, tmp_path)
    place_env.git("submodule", "add", str(tmp_path / "upstream-lib"), "vendor/other")
    place_env.git("commit", "-qm", "Add a second submodule")
    place_env.git("rm", "-q", "--cached", "vendor/lib")
    place_env.git("commit", "-qm", "Drop gitlink")
    assert orphaned_store.is_dir()
    chain = place_env.chain_for(place_env.file())
    calls = _spy(monkeypatch)
    result = place.ensure(place_env.ctx(), chain)
    assert result.ok, result.refusal
    assert calls == [_reference(orphaned_store.with_name("other"), "vendor/other"), RECURSIVE]
    assert (chain[0].worktree / "vendor/other/lib.txt").read_text() == "lib\n"
