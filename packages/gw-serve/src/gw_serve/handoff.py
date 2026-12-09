"""Carry the listening socket and instance lock across an exec into new code."""

from __future__ import annotations

import contextlib
import os
import socket
import stat
import sys
from collections.abc import Callable, MutableMapping, Sequence
from dataclasses import dataclass

HANDOFF_ENV = "GW_SERVE_HANDOFF"


@dataclass(frozen=True, slots=True)
class Adopted:
    """The descriptors a successor inherited from the process it replaced."""

    sock: socket.socket
    lock_fd: int


def take(environ: MutableMapping[str, str], *, pid: int) -> Adopted | None:
    """Consume the handoff in *environ*: its descriptors if *pid* wrote it and they hold up.

    The variable is removed either way, so no child process ever sees it. A
    handoff from this *pid* with an unusable socket also gives up the inherited
    lock, so that a normal start can claim the instance.
    """
    value = environ.pop(HANDOFF_ENV, None)
    if value is None:
        return None
    try:
        owner, sock_fd, lock_fd = (int(part) for part in value.split(":"))
    except ValueError:
        return None
    if owner != pid:
        return None
    try:
        lock_mode = os.fstat(lock_fd).st_mode
    except (OSError, OverflowError):
        return None
    sock = _loopback_listener(sock_fd)
    if sock is None:
        # The value is suspect: never close stdio, the socket, or anything but a file.
        if lock_fd > 2 and lock_fd != sock_fd and stat.S_ISREG(lock_mode):
            os.close(lock_fd)
        return None
    sock.set_inheritable(False)
    os.set_inheritable(lock_fd, False)
    return Adopted(sock=sock, lock_fd=lock_fd)


def _loopback_listener(descriptor: int) -> socket.socket | None:
    """Wrap *descriptor* if it is a bound loopback TCP socket; leave it open if not."""
    try:
        sock = socket.socket(fileno=descriptor)
    except (OSError, ValueError, OverflowError):
        return None
    if sock.family == socket.AF_INET and sock.type == socket.SOCK_STREAM:
        with contextlib.suppress(OSError):
            host, port = sock.getsockname()
            if host == "127.0.0.1" and port != 0:
                return sock
    sock.detach()
    return None


def exec_successor(
    sock: socket.socket,
    lock_fd: int,
    *,
    environ: MutableMapping[str, str] = os.environ,
    exec_fn: Callable[[str, list[str]], object] = os.execv,
    executable: str = sys.executable,
    argv: Sequence[str] = sys.orig_argv,
) -> None:
    """Replace this process with a fresh interpreter holding *sock* and *lock_fd*.

    Returning at all means the exec failed; this process is then as it was before.
    """
    sock.set_inheritable(True)
    os.set_inheritable(lock_fd, True)
    environ[HANDOFF_ENV] = f"{os.getpid()}:{sock.fileno()}:{lock_fd}"
    try:
        exec_fn(executable, [executable, *argv[1:]])
    except OSError as exc:
        print(f"gw-serve: exec failed: {exc}", file=sys.stderr, flush=True)
    del environ[HANDOFF_ENV]
    sock.set_inheritable(False)
    os.set_inheritable(lock_fd, False)
