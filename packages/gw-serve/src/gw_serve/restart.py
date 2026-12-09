"""When a running gw-serve restarts: its source settled on new code that imports."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from gw_serve.fingerprint import fingerprint, source_roots


def preflight(
    executable: str = sys.executable,
    *,
    timeout: float = 60.0,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> str | None:
    """Import the server in a fresh interpreter: `None`, or one line saying why it failed."""
    try:
        done = run([executable, "-P", "-c", "import gw_serve.main"], capture_output=True, timeout=timeout, check=False)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return str(exc)
    if done.returncode == 0:
        return None
    lines = [line.strip() for line in done.stderr.decode("utf-8", errors="replace").splitlines() if line.strip()]
    return lines[-1] if lines else f"exit status {done.returncode}"


def _to_stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


class SourceWatch:
    """Polls the source fingerprint taken at construction. No roots: never restarts."""

    def __init__(
        self,
        roots: Sequence[Path],
        *,
        compute: Callable[[Sequence[Path]], str] = fingerprint,
        check: Callable[[], str | None] = preflight,
        interval: float = 5.0,
        retry_after: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = _to_stderr,
    ) -> None:
        self._roots = tuple(roots)
        self._compute = compute
        self._check = check
        self._interval = interval
        self._retry_after = retry_after
        self._clock = clock
        self._log = log
        # `None` (unreadable right now) differs from every fingerprint, so one restart follows.
        self._baseline = self._current() if self._roots else None
        self._pending: str | None = None
        # Fingerprint that failed preflight -> when it was last tried.
        self._failed: dict[str, float] = {}

    @classmethod
    def from_process(cls) -> SourceWatch:
        """Watch the first-party packages this process has imported so far."""
        roots = () if sys.platform == "win32" else source_roots(sys.modules, (sys.prefix, sys.base_prefix))
        return cls(roots)

    @property
    def enabled(self) -> bool:
        return bool(self._roots)

    def _current(self) -> str | None:
        """The fingerprint now, or `None` while a checkout is rewriting the tree."""
        try:
            return self._compute(self._roots)
        except OSError:
            return None

    def poll(self, *, busy: bool) -> bool:
        """One tick. `True` means restart now."""
        current = self._current()
        if current is None:
            return False
        if current == self._baseline:
            self._pending = None
            return False
        if current != self._pending:
            self._pending = current
            return False
        if busy:
            return False
        attempted = self._failed.get(current)
        if attempted is not None and self._clock() - attempted < self._retry_after:
            return False
        detail = self._check()
        if detail is not None:
            if attempted is None:
                self._log(
                    f"gw-serve: source changed but the new code does not import; still serving the old code: {detail}"
                )
            self._failed[current] = self._clock()
            return False
        after = self._current()
        if after is None:
            return False
        if after != current:
            self._pending = None if after == self._baseline else after
            return False
        return True

    @contextmanager
    def running(self, request: Callable[[], None], busy: Callable[[], bool]) -> Iterator[None]:
        """Poll on a daemon thread for the block's duration; call `request` at most once."""
        if not self.enabled:
            yield
            return
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(self._interval):
                # `stop` again: a preflight can outlive the block that started it.
                if self.poll(busy=busy()) and not stop.is_set():
                    request()
                    return

        thread = threading.Thread(target=loop, name="gw-serve-source-watch", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(self._interval + 1)
