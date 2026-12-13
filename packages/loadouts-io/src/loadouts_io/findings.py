"""Findings: content problems as data, never exceptions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True, slots=True)
class Finding:
    """One problem with one file. Severity is data, not structure."""

    severity: Severity
    message: str
    file: Path

    @property
    def is_error(self) -> bool:
        return self.severity == "error"


def error(message: str, file: Path) -> Finding:
    return Finding("error", message, file)


def warning(message: str, file: Path) -> Finding:
    return Finding("warning", message, file)
