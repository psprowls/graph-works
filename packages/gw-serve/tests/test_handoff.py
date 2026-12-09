"""The listening socket and instance lock survive an exec into new code."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from gw_serve import discovery_file as df
from gw_serve import handoff


@pytest.fixture
def listener() -> Iterator[socket.socket]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock


@pytest.fixture
def lock_fd(tmp_path: Path) -> Iterator[int]:
    descriptor = os.open(tmp_path / "instance.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _open_lock(path: Path) -> int:
    """A descriptor `take` may close, so no fixture owns it."""
    return os.open(path, os.O_CREAT | os.O_RDWR, 0o600)


def _assert_closed(descriptor: int) -> None:
    with pytest.raises(OSError):
        os.fstat(descriptor)


def _value(sock_fd: int, lock_fd: int, pid: int | None = None) -> str:
    return f"{os.getpid() if pid is None else pid}:{sock_fd}:{lock_fd}"


def test_take_round_trips_a_prepared_handoff(listener: socket.socket, lock_fd: int) -> None:
    env: dict[str, str] = {}
    port = listener.getsockname()[1]
    sock_fd = listener.fileno()
    calls: list[tuple[str, list[str]]] = []

    def fake_exec(path: str, args: list[str]) -> None:
        assert listener.get_inheritable() is True
        assert os.get_inheritable(lock_fd) is True
        assert env == {handoff.HANDOFF_ENV: _value(sock_fd, lock_fd)}
        calls.append((path, args))

    handoff.exec_successor(listener, lock_fd, environ=env, exec_fn=fake_exec, executable="/py", argv=["old", "-m", "x"])
    assert calls == [("/py", ["/py", "-m", "x"])]
    assert env == {}

    env[handoff.HANDOFF_ENV] = _value(sock_fd, lock_fd)
    listener.set_inheritable(True)
    os.set_inheritable(lock_fd, True)
    adopted = handoff.take(env, pid=os.getpid())
    assert adopted is not None
    try:
        assert adopted.sock.getsockname()[1] == port
        assert adopted.lock_fd == lock_fd
        assert adopted.sock.get_inheritable() is False
        assert os.get_inheritable(lock_fd) is False
        assert env == {}
    finally:
        # Both objects wrap one descriptor; let the fixture's socket own the close.
        adopted.sock.detach()


def test_take_without_a_handoff_returns_none() -> None:
    assert handoff.take({}, pid=os.getpid()) is None


def test_take_ignores_wrong_pid_and_leaves_descriptors_open(listener: socket.socket, lock_fd: int) -> None:
    listener.set_inheritable(True)
    env = {handoff.HANDOFF_ENV: _value(listener.fileno(), lock_fd, pid=os.getpid() + 1)}
    assert handoff.take(env, pid=os.getpid()) is None
    assert env == {}
    assert listener.get_inheritable() is True
    assert listener.getsockname()[1] != 0
    os.fstat(lock_fd)


@pytest.mark.parametrize("value", ["", "x:y:z", "1:2", "1:2:3:4"])
def test_take_ignores_malformed_values(value: str) -> None:
    env = {handoff.HANDOFF_ENV: value}
    assert handoff.take(env, pid=1) is None
    assert env == {}


def test_take_rejects_a_non_socket_and_a_non_loopback_socket(tmp_path: Path) -> None:
    with (tmp_path / "plain").open("wb") as plain:
        lock = _open_lock(tmp_path / "first.lock")
        env = {handoff.HANDOFF_ENV: _value(plain.fileno(), lock)}
        assert handoff.take(env, pid=os.getpid()) is None
        _assert_closed(lock)
        os.fstat(plain.fileno())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as wildcard:
        wildcard.bind(("0.0.0.0", 0))
        lock = _open_lock(tmp_path / "second.lock")
        env = {handoff.HANDOFF_ENV: _value(wildcard.fileno(), lock)}
        assert handoff.take(env, pid=os.getpid()) is None
        _assert_closed(lock)
        assert wildcard.getsockname()[1] != 0


@pytest.mark.parametrize(
    ("kind", "bind"),
    [(socket.SOCK_DGRAM, True), (socket.SOCK_STREAM, False)],
    ids=["datagram", "unbound"],
)
def test_take_rejects_a_socket_that_cannot_be_the_listener(kind: socket.SocketKind, bind: bool, tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, kind) as other:
        if bind:
            other.bind(("127.0.0.1", 0))
        lock = _open_lock(tmp_path / "instance.lock")
        env = {handoff.HANDOFF_ENV: _value(other.fileno(), lock)}
        assert handoff.take(env, pid=os.getpid()) is None
        _assert_closed(lock)
        os.fstat(other.fileno())


def test_rejection_never_closes_stdio(tmp_path: Path) -> None:
    with (tmp_path / "plain").open("wb") as plain:
        env = {handoff.HANDOFF_ENV: _value(plain.fileno(), 2)}
        assert handoff.take(env, pid=os.getpid()) is None
    os.fstat(2)


def test_rejection_never_closes_the_socket_descriptor(tmp_path: Path) -> None:
    with (tmp_path / "plain").open("wb") as plain:
        env = {handoff.HANDOFF_ENV: _value(plain.fileno(), plain.fileno())}
        assert handoff.take(env, pid=os.getpid()) is None
        os.fstat(plain.fileno())


def test_rejection_never_closes_a_lock_descriptor_that_is_not_a_file(tmp_path: Path) -> None:
    with (tmp_path / "plain").open("wb") as plain, socket.socket() as not_a_file:
        env = {handoff.HANDOFF_ENV: _value(plain.fileno(), not_a_file.fileno())}
        assert handoff.take(env, pid=os.getpid()) is None
        os.fstat(not_a_file.fileno())


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fcntl locking")
def test_a_rejected_handoff_leaves_the_instance_claimable(tmp_path: Path) -> None:
    path = df.record_path(tmp_path)
    inherited = _open_lock(path.with_name(f".{path.name}.instance.lock"))
    df.flock(inherited, df.LOCK_EX | df.LOCK_NB)
    with (tmp_path / "plain").open("wb") as plain:
        env = {handoff.HANDOFF_ENV: _value(plain.fileno(), inherited)}
        assert handoff.take(env, pid=os.getpid()) is None
    with df.claim_instance(path) as claim:
        assert claim.acquired is True


def test_take_rejects_a_closed_lock_descriptor(listener: socket.socket, tmp_path: Path) -> None:
    closed = os.open(tmp_path / "gone.lock", os.O_CREAT | os.O_RDWR, 0o600)
    os.close(closed)
    env = {handoff.HANDOFF_ENV: _value(listener.fileno(), closed)}
    assert handoff.take(env, pid=os.getpid()) is None
    assert listener.getsockname()[1] != 0


def test_exec_failure_restores_state(listener: socket.socket, lock_fd: int, capsys: pytest.CaptureFixture[str]) -> None:
    env: dict[str, str] = {}

    def failing_exec(_path: str, _args: list[str]) -> None:
        raise OSError("exec failed")

    handoff.exec_successor(listener, lock_fd, environ=env, exec_fn=failing_exec)
    assert capsys.readouterr().err == "gw-serve: exec failed: exec failed\n"
    assert env == {}
    assert listener.get_inheritable() is False
    assert os.get_inheritable(lock_fd) is False


SUCCESSOR = """
import os
import sys
from pathlib import Path
from gw_serve import discovery_file, handoff

adopted = handoff.take(os.environ, pid=os.getpid())
assert adopted is not None
connection, _ = adopted.sock.accept()
with connection:
    # Sent once the test has dropped its own reference to the lock.
    assert connection.recv(1) == b"!"
    with discovery_file.claim_instance(Path(sys.argv[1])) as second:
        report = f"{os.getpid()}:{adopted.sock.getsockname()[1]}:{second.acquired}"
    connection.sendall(report.encode("ascii"))
"""

CHILD = """
import os
import socket
import sys
from gw_serve import handoff

sock = socket.socket(fileno=int(sys.argv[1]))
print(os.getpid(), flush=True)
handoff.exec_successor(
    sock, int(sys.argv[2]), exec_fn=os.execv, argv=[sys.executable, "-c", sys.argv[3], sys.argv[4]]
)
sys.exit("exec returned")
"""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX descriptor inheritance across exec")
def test_handoff_survives_a_real_exec(listener: socket.socket, tmp_path: Path) -> None:
    port = listener.getsockname()[1]
    path = df.record_path(tmp_path)
    lock = _open_lock(path.with_name(f".{path.name}.instance.lock"))
    try:
        df.flock(lock, df.LOCK_EX | df.LOCK_NB)
        with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
            with subprocess.Popen(
                [sys.executable, "-c", CHILD, str(listener.fileno()), str(lock), SUCCESSOR, str(path)],
                pass_fds=(listener.fileno(), lock),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as child:
                # Closing, not unlocking: from here only the exec chain holds the lock.
                os.close(lock)
                lock = -1
                client.sendall(b"!")
                try:
                    stdout, stderr = child.communicate(timeout=10)
                finally:
                    child.kill()
            assert child.returncode == 0, stderr.decode("utf-8", errors="replace")
            with client.makefile("rb") as stream:
                answered = stream.read()
    finally:
        if lock >= 0:
            os.close(lock)
    assert answered.decode("ascii") == f"{int(stdout)}:{port}:False"
