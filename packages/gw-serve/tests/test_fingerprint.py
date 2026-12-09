"""The source fingerprint that tells a running gw-serve its code moved."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import ModuleType

import gw_serve
import pytest
from gw_serve.fingerprint import fingerprint, source_roots


def _write(path: Path, text: str = "x = 1\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    # A dot-prefixed ancestor: only segments below the root are skipped.
    package = tmp_path / ".gw" / "pkg"
    _write(package / "__init__.py")
    _write(package / "sub" / "a.py")
    return package


def test_fingerprint_changes_when_a_file_changes(root: Path) -> None:
    before = fingerprint((root,))
    _write(root / "sub" / "a.py", "x = 1000\n")
    assert fingerprint((root,)) != before


def test_fingerprint_changes_when_only_the_mtime_changes(root: Path) -> None:
    before = fingerprint((root,))
    os.utime(root / "sub" / "a.py", ns=(1_000_000_000, 1_000_000_000))
    assert fingerprint((root,)) != before


def test_fingerprint_changes_when_a_file_is_added(root: Path) -> None:
    before = fingerprint((root,))
    _write(root / "sub" / "b.py")
    assert fingerprint((root,)) != before


def test_fingerprint_changes_when_a_file_is_removed(root: Path) -> None:
    before = fingerprint((root,))
    (root / "sub" / "a.py").unlink()
    assert fingerprint((root,)) != before


def test_fingerprint_ignores_pycache_dotfiles_pyc_and_backups(root: Path) -> None:
    before = fingerprint((root,))
    for name in ("__pycache__/x.pyc", "__pycache__/y.txt", ".DS_Store", ".cache/z.py", "a.py~", "b.pyc"):
        _write(root / name)
    assert fingerprint((root,)) == before


def test_fingerprint_counts_non_python_files(root: Path) -> None:
    before = fingerprint((root,))
    _write(root / "schema.json", "{}\n")
    assert fingerprint((root,)) != before


def test_fingerprint_does_not_alias_two_roots(tmp_path: Path) -> None:
    one = _write(tmp_path / "one" / "a.py")
    two = _write(tmp_path / "two" / "a.py")
    for path in (one, two):
        os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    assert fingerprint((one.parent,)) != fingerprint((two.parent,))


def test_fingerprint_skips_a_file_that_vanishes(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doomed = _write(root / "gone.py")
    real_stat = Path.stat

    def stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == doomed:
            raise FileNotFoundError(self)
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", stat)
    during = fingerprint((root,))
    monkeypatch.undo()
    doomed.unlink()
    assert during == fingerprint((root,))


def _module(name: str, file: Path) -> ModuleType:
    module = ModuleType(name)
    module.__file__ = str(file)
    return module


def test_source_roots_keeps_only_packages_outside_prefixes(tmp_path: Path) -> None:
    prefix = tmp_path / "prefix"
    outside = _write(tmp_path / "outside" / "__init__.py")
    modules = {
        "inside": _module("inside", _write(prefix / "inside" / "__init__.py")),
        "outside": _module("outside", outside),
        "alias": _module("alias", outside),
        "outside.sub": _module("outside.sub", _write(tmp_path / "outside" / "sub" / "__init__.py")),
        "single": _module("single", _write(tmp_path / "single.py")),
        "__main__": _module("__main__", _write(tmp_path / "main" / "__init__.py")),
        "__mp_main__": _module("__mp_main__", _write(tmp_path / "mp" / "__init__.py")),
        "nofile": ModuleType("nofile"),
    }
    assert source_roots(modules, (str(prefix),)) == (tmp_path / "outside",)


def test_source_roots_of_this_process_include_gw_serve() -> None:
    roots = source_roots(sys.modules, (sys.prefix, sys.base_prefix))
    assert Path(gw_serve.__file__).parent in roots
