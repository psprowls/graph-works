"""A cheap fingerprint of the first-party source trees this process loaded."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from types import ModuleType

_ENTRY_POINTS = frozenset({"__main__", "__mp_main__"})


def source_roots(modules: Mapping[str, ModuleType], prefixes: Iterable[str]) -> tuple[Path, ...]:
    """Directories of the loaded top-level packages that live outside every prefix."""
    excluded = tuple(Path(prefix).resolve() for prefix in prefixes)
    roots: set[Path] = set()
    # A copy: another thread may import while this walks `sys.modules`.
    for name, module in list(modules.items()):
        if "." in name or name in _ENTRY_POINTS:
            continue
        file = getattr(module, "__file__", None)
        if file is None or Path(file).name != "__init__.py":
            continue
        resolved = Path(file).resolve()
        if not any(resolved.is_relative_to(prefix) for prefix in excluded):
            roots.add(resolved.parent)
    return tuple(sorted(roots))


def _skipped(name: str) -> bool:
    return name == "__pycache__" or name.startswith(".")


def fingerprint(roots: Sequence[Path]) -> str:
    """Hex sha256 over the path, size and mtime of every source file under `roots`."""
    entries: list[tuple[str, str, int, int]] = []
    for root in roots:
        for directory, subdirectories, names in os.walk(root):
            subdirectories[:] = [name for name in subdirectories if not _skipped(name)]
            for name in names:
                if _skipped(name) or name.endswith((".pyc", "~")):
                    continue
                path = Path(directory, name)
                try:
                    status = path.stat()
                except FileNotFoundError:
                    continue
                entries.append((str(root), path.relative_to(root).as_posix(), status.st_size, status.st_mtime_ns))
    digest = hashlib.sha256()
    for entry in sorted(entries):
        # `repr` delimits the fields and escapes undecodable filenames.
        digest.update(f"{entry!r}\n".encode())
    return digest.hexdigest()
