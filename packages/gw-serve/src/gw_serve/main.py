"""`gw-serve`: launch the sidecar for one workspace.

The only uvicorn import. The workspace is resolved once here; handlers
re-derive the layout from that fixed root per request.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import os
import secrets
import signal
import socket
import sys
import threading
import types
from collections.abc import Callable, MutableMapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn, cast
from urllib.parse import urlsplit

import uvicorn
from gw_kernel.workspace import discovery
from gw_kernel.workspace.errors import WorkspaceNotFound

from gw_serve import mutations
from gw_serve.app import build_app
from gw_serve.catalog import render
from gw_serve.context import ServeContext
from gw_serve.discovery_file import (
    ServeRecord,
    claim_instance,
    read_record,
    record_path,
    remove_if_owned,
    write_record,
)
from gw_serve.handoff import Adopted, exec_successor, take
from gw_serve.hub import Hub
from gw_serve.restart import SourceWatch
from gw_serve.routes import ROUTES

HOST = "127.0.0.1"
NOT_INITIALIZED = 3
ALREADY_RUNNING = 1
RESTART_FAILED = 1


def version() -> str:
    """Return the installed sidecar version."""
    return importlib.metadata.version("gw-serve")


def bind(port: int) -> socket.socket:
    """Bind and listen on the loopback address."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((HOST, port))
    sock.listen(128)
    return sock


def _hub(server: uvicorn.Server) -> Hub | None:
    """The app's change hub, which exists only once the lifespan has started."""
    return cast("Hub | None", getattr(getattr(server.config.app, "state", None), "hub", None))


class ServeControl:
    """What ends one serve call: a signal, or a request to restart into new source."""

    def __init__(self) -> None:
        self.restart_requested = False
        self.signalled = False
        self._server: uvicorn.Server | None = None
        self._lock = threading.Lock()

    def attach(self, server: uvicorn.Server) -> None:
        """Bind the running server, applying a restart or signal that arrived before it existed."""
        with self._lock:
            self._server = server
            if self.restart_requested or self.signalled:
                self._stop(server)

    def request_restart(self) -> None:
        """Ask the server to drain and return; safe from the source-watch thread."""
        with self._lock:
            self.restart_requested = True
            if self._server is not None:
                self._stop(self._server)

    def note_signal(self) -> None:
        # No lock: a signal handler runs on the main thread, which may already hold it in `attach`.
        self.signalled = True

    def _stop(self, server: uvicorn.Server) -> None:
        # A graceful exit only: no force_exit or timeout, so an in-flight apply finishes.
        hub = _hub(server)
        if hub is not None:
            hub.close_threadsafe()
        server.should_exit = True


class _Server(uvicorn.Server):
    """Close the change hub before uvicorn's graceful shutdown.

    uvicorn waits for open connections *before* running the lifespan
    shutdown, and an SSE stream never closes by itself. Closing the hub ends
    every stream, the connections drain, and the lifespan then stops the
    watcher. `close_threadsafe` because `handle_exit` runs inside a signal
    handler. `shutdown` closes it again for a restart that was applied before
    the lifespan had created the hub.
    """

    def __init__(self, config: uvicorn.Config, control: ServeControl) -> None:
        super().__init__(config)
        self._control = control

    def handle_exit(self, sig: int, frame: types.FrameType | None) -> None:
        self._control.note_signal()
        hub = _hub(self)
        if hub is not None:
            hub.close_threadsafe()
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        hub = _hub(self)
        if hub is not None:
            hub.close()
        await super().shutdown(sockets=sockets)


def serve(app: object, sock: socket.socket, control: ServeControl) -> None:
    """Run Uvicorn with access logging disabled and the change-source lifespan enabled."""
    config = uvicorn.Config(cast(Any, app), access_log=False, log_level="warning", lifespan="on")
    server = _Server(config, control)
    control.attach(server)
    server.run(sockets=[sock])


def parse_origin(value: str) -> str:
    """An exact ``scheme://host[:port]`` origin or the literal ``null``, or an argparse error naming *value*.

    ``null`` is the opaque origin a browser sends from ``file://`` pages, sandboxed
    iframes and ``data:`` documents. It is matched case-sensitively because that is
    the only spelling a browser sends and the guard compares strings exactly.
    """
    if value == "null":
        return value
    parts = urlsplit(value)
    try:
        port_ok = parts.port is None or parts.port > 0
    except ValueError:
        port_ok = False
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or not port_ok
        or value != f"{parts.scheme}://{parts.netloc}"
    ):
        raise argparse.ArgumentTypeError(f"invalid origin {value!r}: expected http(s)://host[:port] or null")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gw-serve", description="Serve one graph-works workspace over loopback HTTP.")
    parser.add_argument("--workspace", default="", help="Workspace path (default: GRAPH_WORKS_DIR, then git walk-up).")
    parser.add_argument("--port", type=int, default=0, help="Port on 127.0.0.1 (default 0: ephemeral).")
    parser.add_argument(
        "--allow-origin",
        action="append",
        type=parse_origin,
        default=[],
        metavar="ORIGIN",
        help=(
            "Answer CORS for this exact origin (repeatable), e.g. http://127.0.0.1:4780. "
            "The literal null admits pages with an opaque origin (file://, sandboxed iframes, data: documents); "
            "the token still authenticates every request."
        ),
    )
    parser.add_argument("--describe", action="store_true", help="Print the route catalog as JSON and exit.")
    return parser


def _release(adopted: Adopted | None) -> None:
    """Close inherited descriptors that no instance claim will own."""
    if adopted is not None:
        adopted.sock.close()
        os.close(adopted.lock_fd)


def main(
    argv: Sequence[str] | None = None,
    *,
    serve_fn: Callable[[object, socket.socket, ServeControl], None] = serve,
    source_watch: SourceWatch | None = None,
    exec_fn: Callable[[str, list[str]], object] = os.execv,
    environ: MutableMapping[str, str] = os.environ,
) -> int:
    """Run one sidecar instance and return its process exit status.

    When the watched source changes, the process execs itself in place, handing
    its listening socket and instance lock to the successor.
    """
    # First, so that no subprocess can inherit the handoff variable.
    adopted = take(environ, pid=os.getpid())
    args = _parser().parse_args(argv)
    watch = source_watch if source_watch is not None else SourceWatch.from_process()
    if args.describe:
        _release(adopted)
        sys.stdout.write(render(ROUTES, version()))
        return 0
    try:
        layout = discovery.resolve(workspace=args.workspace or None, cwd=Path.cwd(), environ=environ)
    except WorkspaceNotFound as exc:
        _release(adopted)
        print(f"Error: {exc}", file=sys.stderr)
        return NOT_INITIALIZED
    path = record_path(layout.cache_dir)
    status = 0
    with claim_instance(path, adopt=adopted.lock_fd if adopted else None) as claim:
        if not claim.acquired:
            location = f" at {claim.running.url()}" if claim.running is not None else ""
            print(f"gw-serve already running for {layout.root}{location}", file=sys.stderr)
            return ALREADY_RUNNING
        sock = adopted.sock if adopted else bind(args.port)
        port = sock.getsockname()[1]
        pid = os.getpid()
        context = ServeContext(root=layout.root, cwd=Path.cwd(), port=port, pid=pid, gw_version=version())
        spare: socket.socket | None = None
        try:
            # A successor keeps the identity its clients already hold.
            previous = read_record(path) if adopted else None
            if previous is not None and previous.pid == pid and previous.port == port:
                token, started_at = previous.token, previous.started_at
            else:
                token = secrets.token_urlsafe(32)
                started_at = datetime.now(UTC).isoformat(timespec="seconds")
            write_record(
                path,
                ServeRecord(
                    pid=pid,
                    host=HOST,
                    port=port,
                    token=token,
                    gw_version=version(),
                    workspace=str(layout.root),
                    started_at=started_at,
                ),
            )
            print(f"gw-serve listening on http://{HOST}:{port} (serve.json: {path})", file=sys.stderr)
            # uvicorn closes the sockets it serves; the duplicate keeps the port open for a successor.
            spare = sock.dup() if watch.enabled else None
            control = ServeControl()
            # Uvicorn 0.53 restores and replays captured signals after its graceful
            # shutdown. Keep a temporary parent handler so SIGTERM still requests
            # Uvicorn's graceful shutdown but does not subsequently terminate us.
            # It stays through the exec, so no SIGTERM strands a stale serve.json.
            previous_term = signal.signal(signal.SIGTERM, lambda _signal, _frame: control.note_signal())
            try:
                app = build_app(context, token=token, allow_origins=frozenset(args.allow_origin))
                with watch.running(control.request_restart, mutations.busy):
                    serve_fn(app, sock, control)
                if control.restart_requested and not control.signalled and spare is not None:
                    print("gw-serve: source changed; restarting in place", file=sys.stderr)
                    sys.stdout.flush()
                    sys.stderr.flush()
                    assert claim.descriptor is not None  # an acquired claim always holds one
                    exec_successor(spare, claim.descriptor, environ=environ, exec_fn=exec_fn)
                    # Still here: the exec failed.
                    print("gw-serve: restart failed; exiting", file=sys.stderr)
                    status = RESTART_FAILED
            finally:
                signal.signal(signal.SIGTERM, previous_term)
        finally:
            remove_if_owned(path, pid)
            sock.close()
            if spare is not None:
                spare.close()
    return status


def run() -> NoReturn:
    """Exit the console script with :func:`main`'s status."""
    raise SystemExit(main())


if __name__ == "__main__":  # pragma: no cover
    run()
