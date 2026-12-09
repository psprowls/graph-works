"""Tests for the ``gw-serve`` launch boundary."""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import signal
import socket
import sys
import threading
import types
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import cast

import code_graph_io.exit_codes as codes
import pytest
import uvicorn
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_serve import discovery_file as df
from gw_serve import main as serve_main
from gw_serve import mutations
from gw_serve.app import build_app
from gw_serve.context import ServeContext
from gw_serve.handoff import HANDOFF_ENV
from gw_serve.restart import SourceWatch


def _launch_without_http_until_released(workspace: str, started: object, release: object, result: object) -> None:
    """Hold a real launcher after its record write but before HTTP readiness."""

    def wait_for_release(_app: object, _sock: socket.socket, _control: serve_main.ServeControl) -> None:
        assert isinstance(started, multiprocessing.synchronize.Event)
        assert isinstance(release, multiprocessing.synchronize.Event)
        started.set()
        assert release.wait(timeout=10)

    assert isinstance(result, multiprocessing.queues.Queue)
    result.put(serve_main.main(["--workspace", workspace], serve_fn=wait_for_release, source_watch=SourceWatch(())))


def test_exit_codes_mirror_the_cli() -> None:
    assert serve_main.NOT_INITIALIZED == codes.NOT_INITIALIZED


def test_describe_needs_no_workspace(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GRAPH_WORKS_DIR", raising=False)
    assert serve_main.main(["--describe"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["server"] == "gw-serve" and doc["version"] == serve_main.version()


def test_no_workspace_exits_not_initialized_before_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GRAPH_WORKS_DIR", raising=False)
    called = []
    assert serve_main.main([], serve_fn=lambda app, sock, control: called.append(1)) == 3
    assert called == [] and "Error" in capsys.readouterr().err


def test_launch_writes_serve_json_then_removes_it(
    workspace: WorkspaceLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    path = df.record_path(workspace.cache_dir)
    record_seen: df.ServeRecord | None = None
    port_seen: int | None = None

    def fake_serve(_app: object, sock: socket.socket, _control: serve_main.ServeControl) -> None:
        nonlocal port_seen, record_seen
        record = df.read_record(path)
        assert record is not None
        record_seen = record
        port_seen = sock.getsockname()[1]

    assert serve_main.main(["--workspace", str(workspace.root)], serve_fn=fake_serve, source_watch=SourceWatch(())) == 0
    assert record_seen is not None and port_seen is not None
    assert record_seen.pid == os.getpid() and record_seen.port == port_seen and record_seen.host == "127.0.0.1"
    assert record_seen.workspace == str(workspace.root) and len(record_seen.token) >= 32
    assert not path.exists()
    err = capsys.readouterr().err
    assert record_seen.token not in err and "listening on" in err


def test_a_live_instance_refuses_a_second_launch(
    workspace: WorkspaceLayout, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = df.ServeRecord(pid=1, host="127.0.0.1", port=9, token="x", gw_version="v", workspace="w", started_at="s")

    @contextmanager
    def already_claimed(_path: Path, *, adopt: int | None = None) -> Iterator[df.InstanceClaim]:
        yield df.InstanceClaim(acquired=False, running=live)

    monkeypatch.setattr(serve_main, "claim_instance", already_claimed)
    assert (
        serve_main.main(
            ["--workspace", str(workspace.root)], serve_fn=lambda a, s, c: None, source_watch=SourceWatch(())
        )
        == 1
    )
    err = capsys.readouterr().err
    assert "already running" in err and "http://127.0.0.1:9" in err


@pytest.mark.skipif(os.name == "nt", reason="POSIX fcntl locking")
def test_simultaneous_launch_refuses_before_first_health_readiness(
    workspace: WorkspaceLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second process cannot replace a first sidecar's pre-health record."""
    context = multiprocessing.get_context("spawn")
    started = context.Event()
    release = context.Event()
    result = context.Queue()
    first = context.Process(
        target=_launch_without_http_until_released, args=(str(workspace.root), started, release, result)
    )
    first.start()
    try:
        assert started.wait(timeout=10)
        assert (
            serve_main.main(
                ["--workspace", str(workspace.root)],
                serve_fn=lambda _app, _sock, _control: None,
                source_watch=SourceWatch(()),
            )
            == 1
        )
        assert "already running" in capsys.readouterr().err
    finally:
        release.set()
        first.join(timeout=10)
        if first.is_alive():
            first.terminate()
            first.join(timeout=10)
    assert first.exitcode == 0
    assert result.get(timeout=1) == 0


def test_a_stale_file_is_overwritten(workspace: WorkspaceLayout) -> None:
    path = df.record_path(workspace.cache_dir)
    df.write_record(
        path,
        df.ServeRecord(
            pid=2**22 + 7, host="127.0.0.1", port=9, token="old", gw_version="v", workspace="w", started_at="s"
        ),
    )
    tokens = []
    serve_main.main(
        ["--workspace", str(workspace.root)],
        serve_fn=lambda _app, _sock, _control: tokens.append(cast(df.ServeRecord, df.read_record(path)).token),
        source_watch=SourceWatch(()),
    )
    assert tokens and tokens[0] != "old"


def test_another_pids_file_survives_exit(workspace: WorkspaceLayout) -> None:
    path = df.record_path(workspace.cache_dir)

    def hijack(_app: object, _sock: socket.socket, _control: serve_main.ServeControl) -> None:
        df.write_record(
            path,
            df.ServeRecord(
                pid=os.getpid() + 1, host="127.0.0.1", port=9, token="t", gw_version="v", workspace="w", started_at="s"
            ),
        )

    serve_main.main(["--workspace", str(workspace.root)], serve_fn=hijack, source_watch=SourceWatch(()))
    assert path.exists()


@pytest.mark.parametrize(
    "bad",
    [
        "localhost:5173",
        "ftp://a.b",
        "http://a.b/",
        "http://a.b/path",
        "http://a.b?q=1",
        "http://a.b#f",
        "http://",
        "http://u@a.b",
        "http://a.b:99999",
        "",
        "Null",
        "NULL",
        "null/",
        " null",
        "null ",
        "file://",
    ],
)
def test_a_malformed_origin_exits_2_naming_it(bad: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        serve_main.main(["--describe", "--allow-origin", bad])
    assert exc.value.code == 2
    assert repr(bad) in capsys.readouterr().err


def test_allow_origin_is_repeatable_and_reaches_the_guard(workspace: WorkspaceLayout) -> None:
    seen: list[object] = []

    def fake_serve(app: object, _sock: socket.socket, _control: serve_main.ServeControl) -> None:
        seen.append(app)

    argv = [
        "--workspace",
        str(workspace.root),
        "--allow-origin",
        "http://127.0.0.1:4780",
        "--allow-origin",
        "http://localhost:5173",
    ]
    assert serve_main.main(argv, serve_fn=fake_serve, source_watch=SourceWatch(())) == 0

    (middleware,) = seen[0].user_middleware  # type: ignore[attr-defined]
    assert middleware.kwargs["allow_origins"] == frozenset({"http://127.0.0.1:4780", "http://localhost:5173"})


def test_no_flag_means_an_empty_allow_list(workspace: WorkspaceLayout) -> None:
    seen: list[object] = []
    assert (
        serve_main.main(
            ["--workspace", str(workspace.root)],
            serve_fn=lambda app, _sock, _control: seen.append(app),
            source_watch=SourceWatch(()),
        )
        == 0
    )
    assert seen[0].user_middleware[0].kwargs["allow_origins"] == frozenset()  # type: ignore[attr-defined]


def test_the_null_origin_parses_to_itself() -> None:
    assert serve_main.parse_origin("null") == "null"


def test_a_malformed_origin_names_null_as_an_accepted_form(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        serve_main.main(["--describe", "--allow-origin", "Null"])
    assert "expected http(s)://host[:port] or null" in capsys.readouterr().err


def test_the_null_origin_reaches_the_guard_beside_a_url_origin(workspace: WorkspaceLayout) -> None:
    seen: list[object] = []

    def fake_serve(app: object, _sock: socket.socket, _control: serve_main.ServeControl) -> None:
        seen.append(app)

    argv = [
        "--workspace",
        str(workspace.root),
        "--allow-origin",
        "http://127.0.0.1:5188",
        "--allow-origin",
        "null",
    ]
    assert serve_main.main(argv, serve_fn=fake_serve, source_watch=SourceWatch(())) == 0

    (middleware,) = seen[0].user_middleware  # type: ignore[attr-defined]
    assert middleware.kwargs["allow_origins"] == frozenset({"http://127.0.0.1:5188", "null"})


def test_help_names_the_null_origin(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        serve_main.main(["--help"])
    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "The literal null admits pages with an opaque origin" in help_text


class _EnabledWatch(SourceWatch):
    """A watch that is on but never polls: the fake serve stands in for the monitor."""

    def __init__(self) -> None:
        super().__init__(())
        self.callbacks: list[tuple[Callable[[], None], Callable[[], bool]]] = []

    @property
    def enabled(self) -> bool:
        return True

    def running(self, request: Callable[[], None], busy: Callable[[], bool]) -> AbstractContextManager[None]:
        self.callbacks.append((request, busy))
        return nullcontext()


def _restarting(_app: object, _sock: socket.socket, control: serve_main.ServeControl) -> None:
    control.request_restart()


def _unexpected_exec(_path: str, _args: list[str]) -> None:
    raise AssertionError("exec must not run")


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor inheritance")
def test_changed_source_execs_with_the_original_command_line(
    workspace: WorkspaceLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    path = df.record_path(workspace.cache_dir)
    environ: dict[str, str] = {}
    calls: list[tuple[str, list[str]]] = []
    watch = _EnabledWatch()
    previous_term = signal.getsignal(signal.SIGTERM)

    def exec_fn(executable: str, args: list[str]) -> None:
        calls.append((executable, args))
        record = df.read_record(path)
        assert record is not None and record.pid == os.getpid()
        pid, sock_fd, lock_fd = (int(part) for part in environ[HANDOFF_ENV].split(":"))
        assert pid == os.getpid()
        assert os.get_inheritable(sock_fd) and os.get_inheritable(lock_fd)
        # uvicorn would have closed the served socket; the spare keeps the port listening.
        with socket.create_connection(("127.0.0.1", record.port), timeout=2):
            pass
        assert signal.getsignal(signal.SIGTERM) is not previous_term

    def fake_serve(_app: object, sock: socket.socket, control: serve_main.ServeControl) -> None:
        sock.close()
        control.request_restart()

    status = serve_main.main(
        ["--workspace", str(workspace.root)],
        serve_fn=fake_serve,
        source_watch=watch,
        exec_fn=exec_fn,
        environ=environ,
    )

    assert status == serve_main.RESTART_FAILED
    assert calls == [(sys.executable, [sys.executable, *sys.orig_argv[1:]])]
    ((_request, busy),) = watch.callbacks
    assert busy is mutations.busy
    assert signal.getsignal(signal.SIGTERM) is previous_term
    err = capsys.readouterr().err
    assert "gw-serve: source changed; restarting in place" in err and "gw-serve: restart failed; exiting" in err


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor inheritance")
def test_exec_failure_cleans_up_and_exits_nonzero(
    workspace: WorkspaceLayout, capsys: pytest.CaptureFixture[str]
) -> None:
    environ: dict[str, str] = {}

    def exec_fn(_path: str, _args: list[str]) -> None:
        raise OSError("no such interpreter")

    status = serve_main.main(
        ["--workspace", str(workspace.root)],
        serve_fn=_restarting,
        source_watch=_EnabledWatch(),
        exec_fn=exec_fn,
        environ=environ,
    )

    assert status == 1
    assert not df.record_path(workspace.cache_dir).exists()
    assert HANDOFF_ENV not in environ
    assert "gw-serve: exec failed: no such interpreter" in capsys.readouterr().err


def test_signal_during_restart_drain_exits_without_exec(workspace: WorkspaceLayout) -> None:
    def fake_serve(_app: object, _sock: socket.socket, control: serve_main.ServeControl) -> None:
        control.request_restart()
        control.note_signal()

    status = serve_main.main(
        ["--workspace", str(workspace.root)],
        serve_fn=fake_serve,
        source_watch=_EnabledWatch(),
        exec_fn=_unexpected_exec,
        environ={},
    )

    assert status == 0
    assert not df.record_path(workspace.cache_dir).exists()


def test_sigterm_reaching_the_temporary_handler_prevents_exec(workspace: WorkspaceLayout) -> None:
    def fake_serve(_app: object, _sock: socket.socket, control: serve_main.ServeControl) -> None:
        control.request_restart()
        signal.raise_signal(signal.SIGTERM)

    status = serve_main.main(
        ["--workspace", str(workspace.root)],
        serve_fn=fake_serve,
        source_watch=_EnabledWatch(),
        exec_fn=_unexpected_exec,
        environ={},
    )

    assert status == 0
    assert not df.record_path(workspace.cache_dir).exists()


def test_disabled_watch_keeps_no_spare_socket_and_never_execs(
    workspace: WorkspaceLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_dup(_self: socket.socket) -> socket.socket:
        raise AssertionError("no spare socket without a watch")

    monkeypatch.setattr(socket.socket, "dup", no_dup)
    status = serve_main.main(
        ["--workspace", str(workspace.root)],
        serve_fn=_restarting,
        source_watch=SourceWatch(()),
        exec_fn=_unexpected_exec,
        environ={},
    )

    assert status == 0
    assert not df.record_path(workspace.cache_dir).exists()


def _fake_server(hub: object | None) -> uvicorn.Server:
    state = types.SimpleNamespace() if hub is None else types.SimpleNamespace(hub=hub)
    config = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
    return cast(uvicorn.Server, types.SimpleNamespace(config=config, should_exit=False))


class _FakeHub:
    def __init__(self) -> None:
        self.closed = 0

    def close_threadsafe(self) -> None:
        self.closed += 1


def test_restart_requested_before_attach_applies_on_attach() -> None:
    hub = _FakeHub()
    server = _fake_server(hub)
    control = serve_main.ServeControl()

    control.request_restart()
    control.attach(server)

    assert server.should_exit is True and hub.closed == 1


def test_restart_after_attach_looks_the_hub_up_when_it_applies() -> None:
    hub = _FakeHub()
    server = _fake_server(None)
    control = serve_main.ServeControl()
    control.attach(server)
    assert server.should_exit is False

    server.config.app.state.hub = hub  # type: ignore[union-attr]  # the lifespan creates it during startup
    control.request_restart()

    assert server.should_exit is True and hub.closed == 1 and control.restart_requested


def test_restart_without_a_hub_still_stops_the_server() -> None:
    server = _fake_server(None)
    control = serve_main.ServeControl()
    control.attach(server)

    control.request_restart()

    assert server.should_exit is True


def test_a_signal_noted_before_attach_stops_the_server_without_a_restart() -> None:
    hub = _FakeHub()
    server = _fake_server(hub)
    control = serve_main.ServeControl()

    control.note_signal()
    control.attach(server)

    assert server.should_exit is True and hub.closed == 1
    assert control.restart_requested is False


def test_a_signal_is_noted_while_the_control_lock_is_held() -> None:
    control = serve_main.ServeControl()
    with control._lock:
        control.note_signal()
    assert control.signalled


def test_handle_exit_notes_the_signal_and_closes_the_hub() -> None:
    hub = _FakeHub()
    app = types.SimpleNamespace(state=types.SimpleNamespace(hub=hub))
    control = serve_main.ServeControl()
    server = serve_main._Server(uvicorn.Config(app), control)

    server.handle_exit(signal.SIGTERM, None)

    assert control.signalled and server.should_exit and hub.closed == 1


@pytest.mark.parametrize("has_hub", [True, False])
def test_shutdown_closes_the_hub_before_uvicorn_drains(monkeypatch: pytest.MonkeyPatch, has_hub: bool) -> None:
    order: list[str] = []

    async def drain(_self: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
        order.append("drain")

    monkeypatch.setattr(uvicorn.Server, "shutdown", drain)
    state = types.SimpleNamespace()
    if has_hub:
        state.hub = types.SimpleNamespace(close=lambda: order.append("close"))
    server = serve_main._Server(uvicorn.Config(types.SimpleNamespace(state=state)), serve_main.ServeControl())

    asyncio.run(server.shutdown())

    assert order == (["close", "drain"] if has_hub else ["drain"])


def test_a_restart_requested_before_serving_returns_from_the_real_server(workspace: WorkspaceLayout) -> None:
    """The hub does not exist at attach time; startup creates it and shutdown must still close it."""
    app = build_app(ServeContext(workspace.root, workspace.root, 8123, os.getpid(), "test"), token="t")
    control = serve_main.ServeControl()
    control.request_restart()
    sock = serve_main.bind(0)
    thread = threading.Thread(target=serve_main.serve, args=(app, sock, control), daemon=True)

    thread.start()
    thread.join(15)

    assert not thread.is_alive()
    assert app.state.hub.closed
    assert not control.signalled


def test_describe_releases_an_adopted_handoff(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    with _handoff(tmp_path / "lock") as (environ, sock_fd, lock_fd):
        assert serve_main.main(["--describe"], environ=environ) == 0
        assert _closed(sock_fd) and _closed(lock_fd)
    assert HANDOFF_ENV not in environ


def test_no_workspace_releases_an_adopted_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GRAPH_WORKS_DIR", raising=False)
    with _handoff(tmp_path / "lock") as (environ, sock_fd, lock_fd):
        assert serve_main.main([], environ=environ, source_watch=SourceWatch(())) == 3
        assert _closed(sock_fd) and _closed(lock_fd)


def _closed(descriptor: int) -> bool:
    try:
        os.fstat(descriptor)
    except OSError:
        return True
    return False


@contextmanager
def _handoff(lock_path: Path, *, pid: int | None = None) -> Iterator[tuple[dict[str, str], int, int]]:
    """An environment naming a listening socket and a lock file, as a predecessor leaves it.

    Descriptors `main` did not consume are closed here.
    """
    sock = serve_main.bind(0)
    sock_fd = sock.detach()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    owner = os.getpid() if pid is None else pid
    try:
        yield {HANDOFF_ENV: f"{owner}:{sock_fd}:{lock_fd}"}, sock_fd, lock_fd
    finally:
        for descriptor in (sock_fd, lock_fd):
            if not _closed(descriptor):
                os.close(descriptor)


def _port_of(descriptor: int) -> int:
    sock = socket.socket(fileno=descriptor)
    try:
        return int(sock.getsockname()[1])
    finally:
        sock.detach()


def _run_adopted(workspace: WorkspaceLayout, *, record_pid: int, pid: int | None = None) -> tuple[int, df.ServeRecord]:
    """Start over a handoff with a predecessor's record on disk; return the old port and what was served."""
    path = df.record_path(workspace.cache_dir)
    seen: list[df.ServeRecord] = []

    def fake_serve(_app: object, sock: socket.socket, _control: serve_main.ServeControl) -> None:
        record = df.read_record(path)
        assert record is not None and record.port == sock.getsockname()[1]
        seen.append(record)

    with _handoff(path.with_name(f".{path.name}.instance.lock"), pid=pid) as (environ, sock_fd, _lock_fd):
        port = _port_of(sock_fd)
        df.write_record(
            path,
            df.ServeRecord(
                pid=record_pid,
                host="127.0.0.1",
                port=port,
                token="inherited-token",
                gw_version="older",
                workspace=str(workspace.root),
                started_at="2026-01-01T00:00:00+00:00",
            ),
        )
        status = serve_main.main(
            ["--workspace", str(workspace.root), "--port", "0"],
            serve_fn=fake_serve,
            source_watch=SourceWatch(()),
            environ=environ,
        )
        assert status == 0
        assert HANDOFF_ENV not in environ
    return port, seen[0]


@pytest.mark.skipif(os.name == "nt", reason="POSIX fcntl locking")
def test_handoff_start_reuses_socket_token_and_started_at(workspace: WorkspaceLayout) -> None:
    port, record = _run_adopted(workspace, record_pid=os.getpid())

    assert record.port == port
    assert record.token == "inherited-token" and record.started_at == "2026-01-01T00:00:00+00:00"
    assert record.gw_version == serve_main.version()
    assert not df.record_path(workspace.cache_dir).exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX fcntl locking")
def test_handoff_with_foreign_record_writes_fresh_token(workspace: WorkspaceLayout) -> None:
    port, record = _run_adopted(workspace, record_pid=os.getpid() + 1)

    assert record.port == port and record.pid == os.getpid()
    assert record.token != "inherited-token" and record.started_at != "2026-01-01T00:00:00+00:00"


@pytest.mark.skipif(os.name == "nt", reason="POSIX fcntl locking")
def test_handoff_with_wrong_pid_starts_normally(workspace: WorkspaceLayout) -> None:
    # A dead pid in the record, so the normal claim does not health-check it.
    port, record = _run_adopted(workspace, record_pid=2**22 + 7, pid=os.getpid() + 1)

    assert record.port != port
    assert record.token != "inherited-token"
