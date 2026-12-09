"""The source watch: when a running gw-serve decides to restart onto new code."""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from gw_serve import mutations
from gw_serve.restart import SourceWatch, preflight

ROOTS = (Path("pkg"),)
FAILURE = "gw-serve: source changed but the new code does not import; still serving the old code: "


class Script:
    """`compute`, `check`, `clock` and `log` fakes. The last scripted value repeats."""

    def __init__(self, *values: str | OSError) -> None:
        self.values = list(values)
        self.results: list[str | None] = []
        self.checks = 0
        self.time = 0.0
        self.lines: list[str] = []

    def compute(self, roots: Sequence[Path]) -> str:
        value = self.values.pop(0) if len(self.values) > 1 else self.values[0]
        if isinstance(value, OSError):
            raise value
        return value

    def check(self) -> str | None:
        self.checks += 1
        return self.results.pop(0) if self.results else None

    def watch(self, roots: Sequence[Path] = ROOTS, *, interval: float = 5.0) -> SourceWatch:
        return SourceWatch(
            roots,
            compute=self.compute,
            check=self.check,
            interval=interval,
            clock=lambda: self.time,
            log=self.lines.append,
        )


def _polls(watch: SourceWatch, count: int) -> list[bool]:
    return [watch.poll(busy=False) for _ in range(count)]


def test_unchanged_never_restarts() -> None:
    script = Script("A")
    assert _polls(script.watch(), 3) == [False, False, False]
    assert script.checks == 0


def test_restart_needs_two_equal_changed_polls() -> None:
    script = Script("A", "B")
    assert _polls(script.watch(), 2) == [False, True]
    assert script.checks == 1


def test_a_moving_fingerprint_does_not_settle() -> None:
    script = Script("A", "B", "C", "D")
    watch = script.watch()
    assert _polls(watch, 3) == [False, False, False]
    assert script.checks == 0
    assert watch.poll(busy=False) is True


def test_busy_mutation_lock_defers_restart() -> None:
    script = Script("A", "B")
    watch = script.watch()
    assert watch.poll(busy=False) is False
    assert watch.poll(busy=True) is False
    assert script.checks == 0
    assert watch.poll(busy=False) is True


def test_failed_preflight_keeps_serving_logs_once_and_retries_after_a_minute() -> None:
    script = Script("A", "B")
    script.results = ["ImportError: x", "ImportError: x"]
    watch = script.watch()
    assert _polls(watch, 2) == [False, False]
    script.time = 59.9
    assert _polls(watch, 3) == [False, False, False]
    assert script.checks == 1
    script.time = 60.0
    assert watch.poll(busy=False) is False
    assert script.checks == 2
    assert script.lines == [FAILURE + "ImportError: x"]
    script.time = 119.9
    assert watch.poll(busy=False) is False
    assert script.checks == 2
    script.time = 120.0
    assert watch.poll(busy=False) is True


def test_new_fingerprint_after_failed_preflight_logs_again() -> None:
    script = Script("A", "B", "B", "C", "C")
    script.results = ["ImportError: x", "ImportError: y"]
    assert _polls(script.watch(), 4) == [False, False, False, False]
    assert script.checks == 2
    assert script.lines == [FAILURE + "ImportError: x", FAILURE + "ImportError: y"]


def test_change_during_preflight_restarts_the_settle() -> None:
    script = Script("A", "B", "B", "C")
    watch = script.watch()
    assert _polls(watch, 2) == [False, False]
    assert script.checks == 1
    assert watch.poll(busy=False) is True
    assert script.checks == 2


def test_return_to_baseline_during_preflight_cancels_the_change() -> None:
    script = Script("A", "B", "B", "A", "B")
    watch = script.watch()
    assert _polls(watch, 3) == [False, False, False]
    assert script.checks == 1


def test_return_to_baseline_cancels_the_pending_change() -> None:
    script = Script("A", "B", "A", "B")
    watch = script.watch()
    assert _polls(watch, 3) == [False, False, False]
    assert script.checks == 0
    assert watch.poll(busy=False) is True


def test_a_tick_that_cannot_read_the_source_keeps_its_state() -> None:
    script = Script("A", NotADirectoryError("pkg"), "B", OSError("gone"), "B")
    assert _polls(script.watch(), 4) == [False, False, False, True]


def test_an_unreadable_source_after_preflight_does_not_restart() -> None:
    script = Script("A", "B", "B", NotADirectoryError("pkg"), "B")
    watch = script.watch()
    assert _polls(watch, 2) == [False, False]
    assert watch.poll(busy=False) is True
    assert script.checks == 2


def test_the_default_log_writes_one_line_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    script = Script("A", "B")
    watch = SourceWatch(ROOTS, compute=script.compute, check=lambda: "boom")
    _polls(watch, 2)
    assert capsys.readouterr().err == FAILURE + "boom\n"


def test_preflight_success_failure_and_timeout() -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def answering(code: int, stderr: bytes) -> Callable[..., subprocess.CompletedProcess[bytes]]:
        def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, code, b"", stderr)

        return run

    def raising(error: Exception) -> Callable[..., subprocess.CompletedProcess[bytes]]:
        def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            raise error

        return run

    assert preflight("py", run=answering(0, b"warning\n")) is None
    assert calls == [
        (["py", "-P", "-c", "import gw_serve.main"], {"capture_output": True, "timeout": 60.0, "check": False})
    ]
    failed = answering(1, b"Traceback\nModuleNotFoundError: x\n\n  \n")
    assert preflight("py", run=failed) == "ModuleNotFoundError: x"
    assert preflight("py", run=answering(1, b"bad \xff\n")) == "bad �"
    assert preflight("py", run=answering(3, b"")) == "exit status 3"
    timed_out = preflight("py", timeout=2.0, run=raising(subprocess.TimeoutExpired("py", 2.0)))
    assert timed_out is not None and "timed out after 2.0 seconds" in timed_out
    assert preflight("py", run=raising(FileNotFoundError("no py"))) == "no py"


def test_preflight_imports_the_real_module() -> None:
    assert preflight() is None


def test_running_calls_request_once_and_stops() -> None:
    script = Script("A", "B")
    requests: list[None] = []
    requested = threading.Event()

    def request() -> None:
        requests.append(None)
        requested.set()

    before = set(threading.enumerate())
    with script.watch(interval=0.01).running(request, lambda: False):
        (thread,) = set(threading.enumerate()) - before
        assert thread.daemon
        assert requested.wait(2)
        thread.join(2)
        assert not thread.is_alive()
    assert requests == [None]


def test_leaving_running_stops_a_watch_that_never_restarts() -> None:
    script = Script("A")
    before = set(threading.enumerate())
    with script.watch(interval=30.0).running(lambda: None, lambda: False):
        (thread,) = set(threading.enumerate()) - before
    assert not thread.is_alive()


def test_no_request_once_the_context_is_leaving() -> None:
    script = Script("A", "B")
    checking = threading.Event()
    release = threading.Event()
    requests: list[None] = []

    def check() -> str | None:
        checking.set()
        release.wait(2)
        return None

    watch = SourceWatch(ROOTS, compute=script.compute, check=check, interval=0.01)
    before = set(threading.enumerate())
    with watch.running(lambda: requests.append(None), lambda: False):
        (thread,) = set(threading.enumerate()) - before
        assert checking.wait(2)
        # Fires after the exit below has set the stop event and is joining.
        threading.Timer(0.1, release.set).start()
    thread.join(2)
    assert requests == []


def test_disabled_watch_starts_no_thread() -> None:
    script = Script("A")
    watch = script.watch(())
    assert watch.enabled is False
    before = threading.active_count()
    with watch.running(lambda: None, lambda: False):
        assert threading.active_count() == before


def test_from_process_watches_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert SourceWatch.from_process().enabled is True


def test_from_process_on_win32_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert SourceWatch.from_process().enabled is False


def test_mutations_busy_reflects_the_lock() -> None:
    assert mutations.busy() is False
    with mutations._LOCK:
        assert mutations.busy() is True
    assert mutations.busy() is False


def test_an_unreadable_baseline_restarts_once_the_source_settles() -> None:
    script = Script(NotADirectoryError("pkg"), "B")
    assert _polls(script.watch(), 2) == [False, True]
