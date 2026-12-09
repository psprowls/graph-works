"""`gw work orchestrate`'s payload projects what the orchestrate shell planned.

Moved from gw-orchestrate's `tests/test_orchestrate_shell.py` and
`tests/kernel_seams/test_workspace_finish.py`. The `_workspace`, `_write` and
`_git_repo` helpers are copied from the first, `_finish_setup` (`setup` there)
and `_next_and_orchestrate` from the second.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.work_schemas import declarations_dir_for, packaged_schemas
from gw_orchestrate import commands as orchestrate
from gw_orchestrate import observation
from gw_pipeline import finish as finish_module
from gw_pipeline.placement import branch_name
from gw_pipeline.repo_context import RepositoryContext
from gw_wire.work import next_payload, orchestrate_payload
from gw_work.commands import run_next
from okf_io import load_bundle
from work_tracker_okf.items import load_items


def _workspace(tmp_path: Path, manifest: str = "version: 1\n", workflow: str = ""):
    tmp_path.mkdir(parents=True, exist_ok=True)
    manifest += "workflow_config: workflow.yaml\n"
    (tmp_path / "workflow.yaml").write_text(f"{workflow}pipeline:\n  rules: []\n", encoding="utf-8")
    (tmp_path / "workspace.yaml").write_text(manifest, encoding="utf-8")
    layout = layout_for(tmp_path)
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    layout.cache_dir.mkdir(parents=True, exist_ok=True)
    # Advances require current work schemas even in this minimal shell workspace.
    declarations = declarations_dir_for(layout)
    for relative, content in packaged_schemas().items():
        destination = declarations / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    return layout


def _write(
    layout,
    path: str,
    *,
    type: str = "Feature",
    phase: str | None = "plan",
    work_status: str = "open",
    affects: tuple[str, ...] = ("packages/a",),
    extra: str = "",
) -> None:
    page = layout.bundle_dir / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    rendered = "affects: []" if not affects else "affects:\n" + "".join(f"- {entry}\n" for entry in affects).rstrip()
    phase_line = f"phase: {phase}\n" if phase is not None else ""
    page.write_text(
        f"---\ntype: {type}\ntitle: {path}\ndescription: d\nstatus: stable\n"
        f"work_status: {work_status}\n{phase_line}effort: medium\nopened: 2026-08-01\n"
        f"updated: 2026-08-01\n{extra}{rendered}\n---\n\n## Summary\nd\n\n## Plan\n\n"
        "| Action | Done when | Rationale |\n| --- | --- | --- |\n",
        encoding="utf-8",
    )


def _git_repo(path: Path) -> Path:
    """A real repository with one commit on `main`."""
    (path / "packages/a").mkdir(parents=True)
    (path / "packages/a/x.py").write_text("one\n", encoding="utf-8")
    for args in (
        ("init", "-b", "main"),
        ("config", "user.email", "t@example.com"),
        ("config", "user.name", "T"),
        ("add", "."),
        ("commit", "-m", "first"),
    ):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True)
    return path


def _finish_setup(tmp_path, monkeypatch, *, nested=False, base_checkout=True, ui_child=True):
    layout = layout_for(tmp_path)
    layout.manifest_path.write_text(
        "version: 1\nworkflow_config: workflow.yaml\nrepositories:\n  core: {path: /core}\n  ui: {path: /ui}\n",
        encoding="utf-8",
    )
    (layout.root / "workflow.yaml").write_text(
        "pipeline:\n  rules:\n    - match: {stage: finish}\n"
        '      prompt_tail: "Auto-drive context: merge target {merge_target}"\n',
        encoding="utf-8",
    )
    root = layout.bundle_dir / "work"
    root.mkdir(parents=True)
    path = "work/epic-a"
    if nested:
        (root / "epic-parent.md").write_text(
            "---\ntype: Epic\nrepo: core\n---\n",
            encoding="utf-8",
        )
        path = "work/epic-parent/children/epic-a"
    page = layout.bundle_dir / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: Epic\nrepo: core\nphase: finish\nwork_status: in-progress\naffects: [packages]\n" + "---\n",
        encoding="utf-8",
    )

    if ui_child:
        # A resolved child that finished into ui makes ui a finish target of the epic (design section 5).
        child = layout.bundle_dir / f"{path}/children/feature-ui.md"
        child.parent.mkdir(parents=True, exist_ok=True)
        child.write_text(
            "---\ntype: Feature\nrepo: ui\nphase: done\nwork_status: resolved\naffects: [packages]\n---\n",
            encoding="utf-8",
        )
        receipt = child.parent / "feature-ui" / "references" / "04-finish-receipt.md"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        sha = "a" * 40
        receipt.write_text(
            f"---\ntype: Explanation\nreceipt_version: 2\nowner: {path}/children/feature-ui\nintegrations:\n"
            f"  - repo: ui\n    source_branch: epic/a\n    source_commit: {sha}\n    target_branch: main\n"
            f"    result_commit: {sha}\n    strategy: attested\n    evidence: accepted\n"
            "    accepted_by: Reviewer\n    reason: Reviewed\n---\n",
            encoding="utf-8",
            newline="\n",
        )

    def observe(repo, **kwargs):
        prefix = str(repo)
        inventory = {"epic/a": (prefix + "/epic",), "epic/parent": (prefix + "/parent",)}
        exists = {prefix + "/epic": True, prefix + "/parent": True}
        usable = {prefix: True, prefix + "/epic": True, prefix + "/parent": True}
        branches = {"main", "trunk", "epic/a", "epic/parent"}
        # The item's computed checkout is a live worktree on its computed branch.

        kind = re.search(r"^type: (\w+)", page.read_text(encoding="utf-8"), re.M).group(1)
        computed = branch_name(path, kind)
        checkout = str((layout.worktrees_dir / prefix.strip("/") / computed).resolve())
        inventory[computed] = (checkout,)
        exists[checkout] = usable[checkout] = True
        branches.add(computed)
        if nested:
            parent_branch = branch_name("work/epic-parent", "Epic")
            parent_checkout = str((layout.worktrees_dir / prefix.strip("/") / parent_branch).resolve())
            inventory[parent_branch] = (parent_checkout,)
            exists[parent_checkout] = usable[parent_checkout] = True
            branches.add(parent_branch)
        if base_checkout:
            inventory["main"] = (prefix,)
            exists[prefix] = True
        return RepositoryContext(
            prefix, prefix, "main", True, inventory, exists, True, usable, branches=frozenset(branches)
        )

    monkeypatch.setattr(finish_module, "observe_repository", observe)
    return layout, load_items(load_bundle(layout.bundle_dir)), path


def _next_and_orchestrate(tmp_path, monkeypatch):
    layout, _items, path = _finish_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(observation, "observe_repository", finish_module.observe_repository)
    monkeypatch.setattr(observation, "repository_identity", lambda p: str(p))
    # Relay dispatch requires an explicit tail, as in initialized workspaces.
    (layout.root / "workflow.yaml").write_text(
        "pipeline:\n  rules:\n    - match: {stage: finish}\n"
        '      prompt_tail: "Auto-drive context: merge target {merge_target}"\n',
        encoding="utf-8",
    )
    return layout, run_next(layout, path), orchestrate.run_orchestrate(layout, path)


def test_next_and_orchestrate_payloads_have_identical_finish_targets(tmp_path, monkeypatch):
    layout, attended, automated = _next_and_orchestrate(tmp_path, monkeypatch)
    assert (
        orchestrate_payload(automated)["dispatches"][0]["finish_targets"]
        == next_payload(attended, bundle_root=layout.bundle_dir)["finish_targets"]
    )


def test_explicit_repo_override_serializes_its_dispatch_repository(tmp_path: Path) -> None:
    layout = _workspace(tmp_path / "workspace")
    repo = _git_repo(tmp_path / "code")
    _write(layout, "work/feature-explicit", phase="design")
    payload = orchestrate_payload(orchestrate.run_orchestrate(layout, "work/feature-explicit", repo=repo))
    assert payload["dispatches"][0]["repo"] == {"name": None, "path": str(repo), "source": "flag"}
