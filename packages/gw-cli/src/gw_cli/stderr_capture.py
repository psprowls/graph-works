"""Capture everything written to stderr for the length of a `--json` command.

Under `--json`, stdout carries exactly one document and stderr must not carry
free text a caller would have to separate from it. `start()` points both
Python's `sys.stderr` and file descriptor 2 (which child processes inherit) at
one temp file; `drain()` returns what landed there since the last drain, so
it can move into the payload's `warnings`; `stop()` puts everything back.

`-v`/`-vv` logging is deliberately not captured: its handlers are retargeted
at a stream on the saved, real fd 2 for the length of the capture.

Python `warnings` need no extra wiring: the default `showwarning` writes to
`sys.stderr` as it stands at call time, which is the capture.

The state is process-wide, as fd 2 itself is: one capture at a time.
"""

from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass
from typing import IO, TextIO

from gw_cli import logging_config

_READ_CHUNK = 65536


@dataclass
class _Capture:
    file: IO[bytes]
    saved_fd: int
    saved_stderr: TextIO
    stream: TextIO
    log_stream: TextIO
    read_pos: int = 0


_capture: _Capture | None = None


def active() -> bool:
    """True while a capture is running."""
    return _capture is not None


def start() -> None:
    """Redirect `sys.stderr` and fd 2 into a temp file. A second call while a
    capture is running does nothing."""
    global _capture
    if _capture is not None:
        return
    sys.stderr.flush()
    file = tempfile.TemporaryFile()  # noqa: SIM115 -- lives until stop()
    saved_fd = os.dup(2)
    saved_stderr = sys.stderr
    os.dup2(file.fileno(), 2)
    stream = os.fdopen(os.dup(file.fileno()), "w", buffering=1, encoding="utf-8", errors="backslashreplace", newline="")
    log_stream = os.fdopen(os.dup(saved_fd), "w", buffering=1, encoding="utf-8", errors="backslashreplace", newline="")
    _capture = _Capture(file, saved_fd, saved_stderr, stream, log_stream)
    sys.stderr = stream
    logging_config.retarget(log_stream)


def drain() -> list[str]:
    """Flush, then return the non-blank lines written since the last drain,
    each `rstrip()`ped. Empty when no capture is running."""
    capture = _capture
    if capture is None:
        return []
    capture.stream.flush()
    fd = capture.file.fileno()
    end = os.lseek(fd, 0, os.SEEK_END)
    os.lseek(fd, capture.read_pos, os.SEEK_SET)
    chunks: list[bytes] = []
    remaining = end - capture.read_pos
    while remaining > 0:
        chunk = os.read(fd, min(remaining, _READ_CHUNK))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    # Leave the shared offset at the end, so later writes through fd 2 append.
    capture.read_pos = os.lseek(fd, 0, os.SEEK_END)
    text = b"".join(chunks).decode("utf-8", errors="replace")
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def stop() -> None:
    """Restore fd 2, `sys.stderr` and the logging streams, then discard the
    temp file. Safe to call twice, and when no capture was started.

    Safety net: whatever was captured but never drained is written, line by
    line, to the restored `sys.stderr` -- captured text is never dropped,
    only moved into the payload by whoever drains it first.
    """
    global _capture
    capture = _capture
    if capture is None:
        return
    leftover: list[str] = []
    try:
        leftover = drain()
    finally:
        _capture = None
        os.dup2(capture.saved_fd, 2)
        os.close(capture.saved_fd)
        sys.stderr = capture.saved_stderr
        logging_config.retarget(capture.saved_stderr)
        capture.log_stream.close()
        capture.stream.close()
        capture.file.close()
    for line in leftover:
        print(line, file=sys.stderr)
