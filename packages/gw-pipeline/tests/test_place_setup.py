"""Placement prepares a fresh worktree: submodules always, configured setup commands in order."""

import shlex
import shutil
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
    reference = f"git submodule update --init --reference {shlex.quote(str(store))} -- vendor/lib"
    assert calls == [reference, RECURSIVE, "true"]
    worktree = chain[0].worktree
    assert (worktree / "vendor/lib/lib.txt").read_text() == "lib\n"
    sub_git_dir = Path(place_env.git("rev-parse", "--absolute-git-dir", cwd=worktree / "vendor/lib"))
    alternates = (sub_git_dir / "objects/info/alternates").read_text().strip()
    assert Path(alternates).resolve() == (store / "objects").resolve()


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
    assert f"--reference {shlex.quote(str(store))} -- vendor/lib" in detail and RECURSIVE in detail
    assert not chain[0].worktree.exists()
