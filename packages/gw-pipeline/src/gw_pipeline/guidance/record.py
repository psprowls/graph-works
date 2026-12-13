"""The kept selection of a stage, and the log of every selection computed.

At plan and execute the selected half of a guidance packet is computed once,
kept in a per-stage record and reused by every later `gw work next` in that
stage while the record's key matches: the stage query's hash, the selection
mode and `GUIDANCE_SELECTOR_VERSION` (D-002). Each computation, never a reuse,
appends one line to the log (D-004).

The record keeps everything the packet shows for an admitted entry, so a
reused selection shows exactly what was selected even after the wiki changed
(D-010); a candidate not admitted keeps only its id and scores.

Receives resolved paths; never resolves a workspace. Reads raise
`RecordError` for a malformed record; the caller turns it into a warning.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

__all__ = [
    "GUIDANCE_SELECTOR_VERSION",
    "GUIDANCE_SUBDIR",
    "JUDGED",
    "LOG_NAME",
    "OFFLINE",
    "RECORDS_SUBDIR",
    "RECORD_SCHEMA_VERSION",
    "GuidanceRecord",
    "LogLine",
    "Mode",
    "RecordError",
    "RecordedCandidate",
    "RecordedEntry",
    "append_log",
    "guidance_paths",
    "query_hash",
    "read_record",
    "record_path",
    "write_record",
]

#: Bumped whenever the record file changes shape. A record with any other
#: version is malformed: it is recomputed and overwritten with a warning.
RECORD_SCHEMA_VERSION: Final = 1
#: Bumped by hand whenever selection or admission changes (the cap, the floor,
#: the scorer, a pinned judge version): what changed is not part of the
#: content key, so nothing else would retire a record made the old way. Modelled
#: on `gw_kernel.guidance.claims.CLAIMS_SCHEMA_VERSION`. Pinned beside
#: `judge.JUDGE_MODEL` by a test, so a model bump cannot land without it (D-012).
GUIDANCE_SELECTOR_VERSION: Final = 1
#: The cache's guidance directory, and the record directory and log inside it.
GUIDANCE_SUBDIR: Final = "guidance"
RECORDS_SUBDIR: Final = "records"
LOG_NAME: Final = "log.jsonl"

Mode = Literal["offline", "judged"]
#: The record's mode: `offline` when the judge setting is off, `judged` when it
#: is on. A judged-mode record is kept only when the judge's result was used.
OFFLINE: Final[Mode] = "offline"
JUDGED: Final[Mode] = "judged"
_MODES: Final = frozenset(("offline", "judged"))


class RecordError(ValueError):
    """A record file that exists but cannot be used: bad JSON, an unknown schema version or a missing field."""


@dataclass(frozen=True, slots=True)
class RecordedEntry:
    """An admitted entry, with everything the packet shows for it."""

    kind: Literal["claim", "decision"]
    id: str
    page: str  # the owning page's concept id
    title: str
    claim: str
    constrains: tuple[str, ...]
    #: The judge's 0 to 1 score when the judge admitted it; `None` for a text-match entry.
    score: float | None = None


@dataclass(frozen=True, slots=True)
class RecordedCandidate:
    """A scored candidate: its id, page, scores and whether it was admitted. Zero scorers included."""

    id: str
    page: str
    text_score: float
    jev_score: float | None
    admitted: bool

    def scores(self) -> dict[str, Any]:
        """Its id, page and scores, as the record and the log both write them."""
        return {"id": self.id, "page": self.page, "text_score": self.text_score, "jev_score": self.jev_score}


@dataclass(frozen=True, slots=True)
class GuidanceRecord:
    selector_version: int
    query_hash: str
    mode: Mode
    judged: bool
    computed_at: str  # ISO 8601, UTC
    admitted: tuple[RecordedEntry, ...]  # in rank order
    candidates: tuple[RecordedCandidate, ...]  # in rank order

    def matches(self, *, query_hash: str, mode: Mode) -> bool:
        """Whether this record may be reused for a run with *query_hash* and *mode* (D-002)."""
        return (
            self.selector_version == GUIDANCE_SELECTOR_VERSION and self.query_hash == query_hash and self.mode == mode
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "record_schema_version": RECORD_SCHEMA_VERSION,
            "selector_version": self.selector_version,
            "query_hash": self.query_hash,
            "mode": self.mode,
            "judged": self.judged,
            "computed_at": self.computed_at,
            "admitted": [
                {
                    "kind": entry.kind,
                    "id": entry.id,
                    "page": entry.page,
                    "title": entry.title,
                    "claim": entry.claim,
                    "constrains": list(entry.constrains),
                    "score": entry.score,
                }
                for entry in self.admitted
            ],
            "candidates": [{**candidate.scores(), "admitted": candidate.admitted} for candidate in self.candidates],
        }

    @classmethod
    def from_json(cls, raw: object) -> GuidanceRecord:
        """The record *raw* describes; `RecordError` when it is not one."""
        data = _mapping(raw, "record")
        version = data.get("record_schema_version")
        if version != RECORD_SCHEMA_VERSION or isinstance(version, bool):
            raise RecordError(f"unknown record schema version {version!r}")
        mode = _str(data, "mode")
        if mode not in _MODES:
            raise RecordError(f"unknown mode {mode!r}")
        return cls(
            selector_version=_int(data, "selector_version"),
            query_hash=_str(data, "query_hash"),
            mode=OFFLINE if mode == "offline" else JUDGED,
            judged=_bool(data, "judged"),
            computed_at=_str(data, "computed_at"),
            admitted=tuple(_entry(item) for item in _list(data, "admitted")),
            candidates=tuple(_candidate(item) for item in _list(data, "candidates")),
        )


@dataclass(frozen=True, slots=True)
class LogLine:
    """One computation: what was asked, how, and what was admitted with its scores."""

    at: str
    item_path: str
    phase: str
    query_hash: str
    mode: Mode
    judged: bool
    judge_latency_ms: float | None
    judge_failure: bool
    admitted: tuple[RecordedCandidate, ...]
    #: The judge attempt, all `None` when the judge setting is off (D-010): the
    #: pinned model, `judged` / `failed: <reason>` / `skipped: no key`, the retry
    #: count, and input tokens and cost summed over requests.
    judge_model: str | None = None
    judge_outcome: str | None = None
    judge_retries: int | None = None
    judge_input_tokens: int | None = None
    judge_cost: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "at": self.at,
            "item_path": self.item_path,
            "phase": self.phase,
            "query_hash": self.query_hash,
            "mode": self.mode,
            "judged": self.judged,
            "judge_latency_ms": self.judge_latency_ms,
            "judge_failure": self.judge_failure,
            "judge_model": self.judge_model,
            "judge_outcome": self.judge_outcome,
            "judge_retries": self.judge_retries,
            "judge_input_tokens": self.judge_input_tokens,
            "judge_cost": self.judge_cost,
            "admitted": [candidate.scores() for candidate in self.admitted],
        }


def guidance_paths(cache_dir: Path) -> tuple[Path, Path]:
    """The record directory and the log under the workspace's resolved *cache_dir*."""
    root = cache_dir / GUIDANCE_SUBDIR
    return root / RECORDS_SUBDIR, root / LOG_NAME


def query_hash(query: str) -> str:
    """The sha256 of the stage query text, hex."""
    return hashlib.sha256(query.encode("utf-8")).hexdigest()


def record_path(records_dir: Path, item_path: str, phase: str) -> Path:
    """`<records_dir>/<item path>/<phase>.json`, the item's canonical path mirrored as directories."""
    return records_dir.joinpath(*item_path.split("/")) / f"{phase}.json"


def read_record(path: Path) -> GuidanceRecord | None:
    """The record at *path*; `None` when there is none.

    Raises `RecordError` when the file exists but cannot be read or used, and
    never for a missing file.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise RecordError(f"unreadable: {exc}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RecordError(f"not JSON: {exc}") from exc
    return GuidanceRecord.from_json(raw)


def write_record(path: Path, record: GuidanceRecord) -> None:
    """Replace *path* atomically: a sibling temp file, then `Path.replace`.

    A reader sees the old record or the new one, never a partial one, and a
    failure before the replace leaves the old record and removes the temp file.
    Propagates `OSError`.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    temp = Path(temp_name)
    try:
        temp.write_text(json.dumps(record.to_json(), indent=2) + "\n", encoding="utf-8", newline="\n")
        temp.replace(path)  # os.replace: atomic on POSIX and Windows alike
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def append_log(path: Path, line: LogLine) -> None:
    """Append *line* to the log at *path* as one JSON object. Propagates `OSError`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(line.to_json(), separators=(",", ":")) + "\n")


def _mapping(raw: object, what: str) -> Mapping[str, Any]:
    if not isinstance(raw, dict):
        raise RecordError(f"{what} is not an object")
    return raw


def _field(data: Mapping[str, Any], key: str) -> object:
    if key not in data:
        raise RecordError(f"missing field {key!r}")
    return data[key]


def _str(data: Mapping[str, Any], key: str) -> str:
    value = _field(data, key)
    if not isinstance(value, str):
        raise RecordError(f"field {key!r} is not a string")
    return value


def _int(data: Mapping[str, Any], key: str) -> int:
    value = _field(data, key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise RecordError(f"field {key!r} is not an integer")
    return value


def _bool(data: Mapping[str, Any], key: str) -> bool:
    value = _field(data, key)
    if not isinstance(value, bool):
        raise RecordError(f"field {key!r} is not a boolean")
    return value


def _float(data: Mapping[str, Any], key: str, *, nullable: bool = False) -> float | None:
    value = _field(data, key)
    if value is None and nullable:
        return None
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise RecordError(f"field {key!r} is not a number")
    return float(value)


def _list(data: Mapping[str, Any], key: str) -> Sequence[object]:
    value = _field(data, key)
    if not isinstance(value, list):
        raise RecordError(f"field {key!r} is not a list")
    return value


def _entry(raw: object) -> RecordedEntry:
    data = _mapping(raw, "admitted entry")
    kind = _str(data, "kind")
    if kind not in ("claim", "decision"):
        raise RecordError(f"unknown entry kind {kind!r}")
    constrains = _list(data, "constrains")
    if not all(isinstance(item, str) for item in constrains):
        raise RecordError("field 'constrains' is not a list of strings")
    return RecordedEntry(
        kind="claim" if kind == "claim" else "decision",
        id=_str(data, "id"),
        page=_str(data, "page"),
        title=_str(data, "title"),
        claim=_str(data, "claim"),
        constrains=tuple(str(item) for item in constrains),
        # Absent in a record written before the judge: a text-match entry.
        score=_float(data, "score", nullable=True) if "score" in data else None,
    )


def _candidate(raw: object) -> RecordedCandidate:
    data = _mapping(raw, "candidate")
    text_score = _float(data, "text_score")
    assert text_score is not None
    return RecordedCandidate(
        id=_str(data, "id"),
        page=_str(data, "page"),
        text_score=text_score,
        jev_score=_float(data, "jev_score", nullable=True),
        admitted=_bool(data, "admitted"),
    )
