"""Acceptance tests for `scripts/check_declared_imports.py`.

Each test builds a throwaway workspace under `tmp_path` and checks it against a
fake `packages_distributions()` map. Run with `just test-guards`.
"""

from __future__ import annotations

from pathlib import Path

import check_declared_imports
import pytest
from check_declared_imports import Finding, check, main

FAKE_DISTRIBUTIONS = {
    "requests": ["requests"],
    "ruamel": ["ruamel.yaml"],
    "markdown_it": ["markdown-it-py"],
    "yaml": ["PyYAML"],
    "pytest": ["pytest"],
    "typer": ["typer"],
}

LAYERS = """
[[tool.importlinter.contracts]]
name = "The application band is a tree of five slices beneath the interfaces"
type = "layers"
layers = [
    "top_a | top_b",
    "mid",
    "low_a : low_b",
]
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _toml_list(items: list[str]) -> str:
    return "[" + ", ".join(f'"{item}"' for item in items) + "]"


def _workspace(root: Path, *, root_dev: list[str] | None = None, layers: bool = True) -> Path:
    dev = _toml_list(root_dev if root_dev is not None else ["pytest>=8.0"])
    _write(
        root / "pyproject.toml",
        f'[project]\nname = "ws"\nversion = "0.0.0"\n\n[dependency-groups]\ndev = {dev}\n' + (LAYERS if layers else ""),
    )
    return root


def _member(
    root: Path,
    name: str,
    *,
    deps: list[str] | None = None,
    optional: dict[str, list[str]] | None = None,
    dev: list[str] | None = None,
    src: dict[str, str] | None = None,
    tests: dict[str, str] | None = None,
) -> None:
    module = name.replace("-", "_")
    text = f'[project]\nname = "{name}"\nversion = "0.1.0"\ndependencies = {_toml_list(deps or [])}\n'
    if optional:
        text += "\n[project.optional-dependencies]\n"
        text += "".join(f"{group} = {_toml_list(reqs)}\n" for group, reqs in optional.items())
    if dev is not None:
        text += f"\n[dependency-groups]\ndev = {_toml_list(dev)}\n"
    pkg = root / "packages" / name
    _write(pkg / "pyproject.toml", text)
    _write(pkg / "src" / module / "__init__.py", "")
    for rel, body in (src or {}).items():
        _write(pkg / "src" / module / rel, body)
    for rel, body in (tests or {}).items():
        _write(pkg / "tests" / rel, body)


def _codes(findings: list[Finding]) -> set[tuple[str, str, str]]:
    return {(f.member, f.scope, f.code) for f in findings}


def test_undeclared_src_import_is_reported(tmp_path: Path) -> None:
    _member(_workspace(tmp_path), "a", src={"m.py": "import requests\n"})
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert len(findings) == 1
    (finding,) = findings
    assert (finding.member, finding.scope, finding.code) == ("a", "src", "undeclared")
    assert "requests" in finding.detail
    assert finding.path.startswith("packages/a/src/a/m.py")


def test_transitive_member_import_is_undeclared(tmp_path: Path) -> None:
    _workspace(tmp_path)
    _member(tmp_path, "c")
    _member(tmp_path, "b", deps=["c>=0.1.0,<0.2"], src={"m.py": "import c\n"})
    _member(tmp_path, "a", deps=["b>=0.1.0,<0.2"], src={"m.py": "import b\nimport c\n"})
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert [(f.member, f.code, f.detail) for f in findings] == [("a", "undeclared", "imports c (distribution c)")]


def test_tests_may_use_dev_group_but_src_may_not(tmp_path: Path) -> None:
    _member(
        _workspace(tmp_path),
        "a",
        dev=["requests"],
        src={"m.py": "import requests\n"},
        tests={"test_m.py": "import requests\n"},
    )
    assert _codes(check(tmp_path, FAKE_DISTRIBUTIONS)) == {("a", "src", "undeclared")}


def test_root_dev_group_third_party_is_shared_but_members_are_not(tmp_path: Path) -> None:
    _workspace(tmp_path, root_dev=["pytest>=8.0", "b"])
    _member(tmp_path, "b")
    _member(tmp_path, "a", tests={"test_m.py": "import pytest\nimport b\n"})
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert [(f.member, f.scope, f.code, f.detail) for f in findings] == [
        ("a", "tests", "undeclared", "imports b (distribution b)")
    ]


def test_unused_runtime_dependency_is_reported(tmp_path: Path) -> None:
    _workspace(tmp_path)
    _member(tmp_path, "b")
    _member(tmp_path, "a", deps=["b>=0.1.0,<0.2", "typer>=0.12"], optional={"extra": ["requests"]}, dev=["PyYAML"])
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert sorted((f.member, f.code, f.detail) for f in findings) == [
        ("a", "unused", "declares b but no src/ module imports it"),
        ("a", "unused", "declares requests but no src/ module imports it"),
        ("a", "unused", "declares typer but no src/ module imports it"),
    ]
    assert {f.path for f in findings} == {"packages/a/pyproject.toml"}


def test_exempt_unused_dependency_is_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _member(_workspace(tmp_path), "a", deps=["typer>=0.12"])
    monkeypatch.setattr(check_declared_imports, "EXEMPT", {("a", "typer"): "a plugin loaded by entry point"})
    assert check(tmp_path, FAKE_DISTRIBUTIONS) == []


def test_stale_exemption_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _member(_workspace(tmp_path), "a", deps=["typer>=0.12"], src={"m.py": "import typer\n"})
    monkeypatch.setattr(
        check_declared_imports,
        "EXEMPT",
        {("a", "typer"): "now imported", ("a", "PyYAML"): "no longer declared"},
    )
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert sorted((f.member, f.code, f.detail) for f in findings) == [
        ("a", "stale-exemption", "EXEMPT names pyyaml, which a declares nowhere"),
        ("a", "stale-exemption", "EXEMPT names typer, which a src/ module now imports"),
    ]


def test_upward_dev_edge_is_reported(tmp_path: Path) -> None:
    _workspace(tmp_path)
    # Shape (a): the dev-group target runtime-depends on the owner, transitively.
    _member(tmp_path, "middle", deps=["low>=0.1.0,<0.2"], src={"m.py": "import low\n"})
    _member(tmp_path, "high", deps=["middle>=0.1.0,<0.2"], src={"m.py": "import middle\n"})
    _member(tmp_path, "low-owner", dev=["high"])
    _member(tmp_path, "low", dev=["high", "low"])
    # Shape (b): the dev-group target sits in a higher layer of the five-slice contract.
    _member(tmp_path, "low-a", dev=["mid", "low-b"])
    _member(tmp_path, "mid")
    _member(tmp_path, "low-b")
    findings = [f for f in check(tmp_path, FAKE_DISTRIBUTIONS) if f.code == "upward-test-edge"]
    assert sorted((f.member, f.scope, f.detail) for f in findings) == [
        ("low", "tests", "dev group names high, which runtime-depends on low"),
        ("low-a", "tests", "dev group names mid, a higher layer of the application-slice contract"),
    ]


def test_pytest_outside_testing_is_reported(tmp_path: Path) -> None:
    _member(_workspace(tmp_path), "a", deps=["pytest>=8.0"], src={"helpers.py": "import pytest\n"})
    assert _codes(check(tmp_path, FAKE_DISTRIBUTIONS)) == {("a", "src", "pytest-in-runtime")}


def test_pytest_inside_testing_package_is_clean(tmp_path: Path) -> None:
    _member(
        _workspace(tmp_path),
        "a",
        optional={"testing": ["pytest>=8.0"]},
        src={"testing.py": "import pytest\n", "sub/testing/x.py": "import pytest\n", "sub/__init__.py": ""},
    )
    assert check(tmp_path, FAKE_DISTRIBUTIONS) == []


def test_non_testing_module_importing_testing_is_reported(tmp_path: Path) -> None:
    _workspace(tmp_path)
    _member(tmp_path, "b", src={"testing.py": ""})
    _member(
        tmp_path,
        "a",
        deps=["b>=0.1.0,<0.2"],
        src={"m.py": "import b.testing\n", "n.py": "from b import testing\n", "testing.py": "import b.testing\n"},
    )
    findings = [f for f in check(tmp_path, FAKE_DISTRIBUTIONS) if f.code == "testing-import"]
    assert sorted(f.path for f in findings) == ["packages/a/src/a/m.py:1", "packages/a/src/a/n.py:1"]


def test_private_module_import_across_members_is_reported(tmp_path: Path) -> None:
    _workspace(tmp_path)
    _member(tmp_path, "b", src={"_private.py": "", "_pkg/__init__.py": "", "_pkg/x.py": ""})
    _member(
        tmp_path,
        "a",
        deps=["b>=0.1.0,<0.2"],
        src={
            "m.py": "from b._private import f\n",
            "n.py": "from b import _private\n",
            "o.py": "import b._pkg.x\n",
            "p.py": "from b import _helper, __version__\n",
        },
    )
    findings = [f for f in check(tmp_path, FAKE_DISTRIBUTIONS) if f.code == "private-module"]
    assert sorted((f.path, f.detail) for f in findings) == [
        ("packages/a/src/a/m.py:1", "imports b._private, a private module of b"),
        ("packages/a/src/a/n.py:1", "imports b._private, a private module of b"),
        ("packages/a/src/a/o.py:1", "imports b._pkg.x, a private module of b"),
    ]


def test_private_module_import_within_member_is_clean(tmp_path: Path) -> None:
    _member(_workspace(tmp_path), "a", src={"_private.py": "", "m.py": "from a._private import f\nimport a._private\n"})
    assert check(tmp_path, FAKE_DISTRIBUTIONS) == []


def test_lazy_and_type_checking_imports_count(tmp_path: Path) -> None:
    body = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    import requests\n"
        "def f():\n"
        "    import ruamel.yaml\n"
        "    from markdown_it import MarkdownIt\n"
    )
    _member(_workspace(tmp_path), "a", src={"m.py": body})
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert sorted(f.detail for f in findings) == [
        "imports markdown_it (distribution markdown-it-py)",
        "imports requests (distribution requests)",
        "imports ruamel (distribution ruamel-yaml)",
    ]


def test_type_checking_only_import_resolves_through_the_member_dev_group(tmp_path: Path) -> None:
    body = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import requests\n"
    _member(_workspace(tmp_path), "a", dev=["requests"], src={"m.py": body})
    assert check(tmp_path, FAKE_DISTRIBUTIONS) == []


def test_function_body_import_does_not_resolve_through_the_dev_group(tmp_path: Path) -> None:
    body = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    pass\ndef f():\n    import requests\n"
    _member(_workspace(tmp_path), "a", dev=["requests"], src={"m.py": body})
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert _codes(findings) == {("a", "src", "undeclared")}


def test_type_checking_only_import_declared_nowhere_is_undeclared(tmp_path: Path) -> None:
    body = "import typing\nif typing.TYPE_CHECKING:\n    import requests\n"
    _member(_workspace(tmp_path), "a", src={"m.py": body})
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert _codes(findings) == {("a", "src", "undeclared")}


def test_test_local_modules_are_not_distributions(tmp_path: Path) -> None:
    _workspace(tmp_path)
    _write(tmp_path / "conftest.py", "")
    _member(
        tmp_path,
        "a",
        tests={
            "helpers.py": "",
            "support/__init__.py": "",
            "support/fake.py": "",
            "deep/nested/fixturelib.py": "",
            "test_m.py": "import helpers\nfrom support.fake import x\nimport fixturelib\nimport conftest\n",
            "fixtures/sample.py": "import nonexistent_thing\n",
        },
    )
    assert check(tmp_path, FAKE_DISTRIBUTIONS) == []


def test_import_name_maps_to_distribution(tmp_path: Path) -> None:
    _member(
        _workspace(tmp_path),
        "a",
        deps=["Ruamel_Yaml>=0.18", "markdown_it_py>=3", "pyyaml"],
        src={"m.py": "import ruamel.yaml\nfrom markdown_it import MarkdownIt\nimport yaml\nimport __future__, os\n"},
    )
    assert check(tmp_path, FAKE_DISTRIBUTIONS) == []


def test_uninstalled_distribution_falls_back_to_its_import_name(tmp_path: Path) -> None:
    # An extra `just sync` does not install has no `packages_distributions()` entry.
    _member(
        _workspace(tmp_path),
        "a",
        optional={"vercel": ["langchain-openai>=1.3"]},
        src={"m.py": "import langchain_openai\nimport not_installed\n"},
    )
    findings = check(tmp_path, FAKE_DISTRIBUTIONS)
    assert [(f.code, f.detail) for f in findings] == [
        ("undeclared", "imports not_installed (no installed distribution)"),
    ]


def test_extras_requirement_parses(tmp_path: Path) -> None:
    _workspace(tmp_path)
    _member(tmp_path, "b", optional={"schemas": []})
    _member(
        tmp_path,
        "a",
        deps=["b[schemas]>=0.1.0,<0.2"],
        optional={"x": ["requests[socks] ; python_version >= '3.12'"]},
        src={"m.py": "import b\nimport requests\n"},
    )
    assert check(tmp_path, FAKE_DISTRIBUTIONS) == []


def test_main_exits_nonzero_on_a_planted_member(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _member(_workspace(tmp_path), "planted", src={"m.py": "import definitely_not_declared\n"})
    assert main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "planted src undeclared: imports definitely_not_declared" in out
    assert "(packages/planted/src/planted/m.py:1)" in out


def test_main_exits_zero_on_a_clean_workspace(tmp_path: Path) -> None:
    _member(_workspace(tmp_path), "clean", src={"m.py": "import os\n"})
    assert main([str(tmp_path)]) == 0
