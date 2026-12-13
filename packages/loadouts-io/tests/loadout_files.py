"""Builders for loadout fixture folders, so tests read as folder contents."""

from __future__ import annotations

from pathlib import Path


def write(folder: Path, filename: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def loadout(folder: Path, filename: str, *lines: str, body: str = "") -> Path:
    """Write `filename` with `lines` as the frontmatter and `body` after it."""
    front = "".join(f"{line}\n" for line in lines)
    return write(folder, filename, f"---\n{front}---\n{body}")
