from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

from cross_tree_reads import covered_globs, is_covered, reads, uncovered_reads
from guard_paths import REPO
from package_units import gate_manifest

F = "packages/gw-kernel/tests/test_x.py"
HEAD = "from pathlib import Path\n"


def test_parents_anchor_and_literal_chain() -> None:
    src = HEAD + 'PACKAGES = Path(__file__).resolve().parents[2]\nP = PACKAGES / "gw-work" / "src"\nx = P / "a.py"\n'
    assert reads(src, F) == ["packages/gw-work/src/a.py"]


def test_a_bound_chain_read_directly_is_a_read() -> None:
    src = HEAD + 'REPO = Path(__file__).resolve().parents[3]\nDOC = REPO / "docs" / "x.md"\nDOC.read_text()\n'
    assert reads(src, F) == ["docs/x.md"]


def test_dynamic_segment_becomes_star() -> None:
    loop = 'for name in ("a", "b"):\n    PACKAGES / name / "src"\n'
    src = HEAD + "PACKAGES = Path(__file__).resolve().parents[2]\n" + loop
    assert reads(src, F) == ["packages/*/src"]


def test_glob_with_fstring() -> None:
    src = 'from pathlib import Path\nroot = Path(__file__).resolve().parents[3]\nroot.glob(f"packages/*/src/{site}")\n'
    assert reads(src, F) == ["packages/*/src/*"]


def test_rglob_and_iterdir() -> None:
    src = HEAD + 'P = Path(__file__).parents[2]\nP.rglob("*.py")\n(P / "gw-work").iterdir()\n'
    assert reads(src, F) == ["packages/**/*.py", "packages/gw-work/*"]


def test_parent_of_a_bound_name() -> None:
    src = HEAD + 'P = Path(__file__).resolve().parents[2]\n(P.parent / "docs").iterdir()\n'
    assert reads(src, F) == ["docs/*"]


def test_upward_search_over_parents_reads_from_the_root() -> None:
    src = HEAD + (
        'SKILL = Path("plugins/gw/SKILL.md")\n'
        "def find():\n    for ancestor in Path(__file__).resolve().parents:\n"
        "        c = ancestor / SKILL\n        c.read_text()\n"
    )
    assert reads(src, F) == ["plugins/gw/SKILL.md"]


def test_same_module_helper_returning_the_root_is_followed() -> None:
    src = HEAD + (
        "def _root():\n    return Path(__file__).resolve().parents[3]\n"
        'def t():\n    root = _root()\n    root.glob("packages/*/src")\n'
    )
    assert reads(src, F) == ["packages/*/src"]


def test_root_passed_to_a_parameter_of_the_same_name() -> None:
    src = HEAD + (
        'def walk(repo_root):\n    packages = repo_root / "packages"\n    packages.glob("*/src")\n'
        "def t():\n    repo_root = Path(__file__).parents[3]\n    walk(repo_root)\n"
    )
    assert reads(src, F) == ["packages/*/src"]


def test_a_local_assignment_shadows_the_module_name() -> None:
    src = HEAD + 'root = Path(__file__).parents[3]\ndef t(tmp_path):\n    root = tmp_path / "r"\n    root / "docs"\n'
    assert reads(src, F) == []


def test_git_pathspec_literal() -> None:
    assert reads('SCOPE = (":(glob)plugins/gw/**",)\n', F) == ["plugins/gw/**"]


def test_tmp_path_and_bundle_strings_are_not_reads() -> None:
    src = 'def t(tmp_path):\n    (tmp_path / "scripts").mkdir()\n    d = {"docs/p.md": "x"}\n'
    assert reads(src, F) == []


def test_reads_above_the_repository_are_ignored() -> None:
    src = HEAD + 'Path(__file__).parents[3].parent / "x"\nPath(__file__).parents[9] / "y"\n'
    assert reads(src, F) == []


def test_dependency_fixture_read_is_covered() -> None:
    manifest = gate_manifest(REPO, cpu_count=1, jobs=1)
    globs = covered_globs(manifest, "gw-kernel")
    assert any(fnmatchcase("packages/okf-io/tests/fixtures/x.md", g) for g in globs)
    assert any(fnmatchcase("scripts/bench_reads.py", g) for g in globs)
    assert not any(fnmatchcase("packages/gw-work/src/a.py", g) for g in globs)


def test_a_units_own_package_directory_is_covered() -> None:
    assert is_covered("packages/gw-kernel", ("packages/gw-kernel/**",))
    assert not is_covered("packages", ("packages/gw-kernel/**",))


def test_upward_search_from_a_bound_name_of_this_file() -> None:
    src = HEAD + 'here = Path(__file__).resolve()\nfor parent in here.parents:\n    (parent / "docs").iterdir()\n'
    assert reads(src, F) == ["docs/*"]


def test_pytest_fixture_returning_the_root_is_followed() -> None:
    src = HEAD + (
        "import pytest\n@pytest.fixture\ndef repo_root():\n    return Path(__file__).parents[3]\n"
        'def test_a(repo_root):\n    (repo_root / "docs" / "a.md").read_text()\n'
    )
    assert reads(src, F) == ["docs/a.md"]


def test_path_of_an_anchored_name() -> None:
    src = HEAD + 'REPO = Path(__file__).parents[3]\n(Path(REPO) / "docs").exists()\n'
    assert reads(src, F) == ["docs"]


def test_path_with_several_arguments() -> None:
    src = HEAD + 'REPO = Path(__file__).parents[3]\nPath(REPO, "docs", "a.md").read_text()\n'
    assert reads(src, F) == ["docs/a.md"]


def test_qualified_pathlib_path() -> None:
    src = 'import pathlib\n(pathlib.Path(__file__).parents[3] / "docs").exists()\n'
    assert reads(src, F) == ["docs"]


def test_absolute_anchor() -> None:
    src = HEAD + '(Path(__file__).absolute().parents[3] / "docs").exists()\n'
    assert reads(src, F) == ["docs"]


def test_root_passed_to_a_parameter_of_another_name() -> None:
    src = HEAD + (
        'def walk(root):\n    (root / "packages").iterdir()\n'
        "def find(base):\n    walk(base)\n"
        "TOP = Path(__file__).parents[3]\ndef t(tmp_path):\n    find(tmp_path)\n    find(base=TOP)\n"
    )
    assert reads(src, F) == ["packages/*"]


def test_guard_paths_imports_are_anchors() -> None:
    src = 'from guard_paths import PACKAGES, REPO as TOP\n(TOP / "docs" / "a.md").read_text()\nPACKAGES.rglob("*.py")\n'
    assert reads(src, "tests/guards/x/test_x.py") == ["docs/a.md", "packages/**/*.py"]


def test_the_walk_covers_package_tests_scripts_tests_and_guards(tmp_path: Path) -> None:
    source = HEAD + '(Path(__file__).parents[{up}] / "elsewhere" / "a").read_text()\n'
    files = {"packages/gw-kernel/tests/test_a.py": 3, "scripts/tests/test_b.py": 2, "tests/guards/x/test_c.py": 3}
    for file, up in files.items():
        (tmp_path / file).parent.mkdir(parents=True)
        (tmp_path / file).write_text(source.format(up=up), encoding="utf-8", newline="\n")
    manifest = gate_manifest(REPO, cpu_count=1, jobs=1)
    assert uncovered_reads(tmp_path, manifest) == {file: ["elsewhere/a"] for file in files}
