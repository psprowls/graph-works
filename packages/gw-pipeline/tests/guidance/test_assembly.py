"""Guidance assembly: whole delivery, claims and ledger streams, degradation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from gw_kernel.guidance.claims import ClaimRow
from gw_kernel.workspace.errors import WorkspaceConfigError
from gw_kernel.workspace.init import apply_init, plan_init
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_pipeline.guidance import assembly as ga
from gw_pipeline.guidance.render import Candidate, GuidanceEntry, page_heading
from gw_pipeline.guidance.selection import select
from okf_io import load_bundle
from tokens_io import count_tokens
from work_tracker_okf.items import IGNORE, load_items


def _cand(entry_id: str, words: int, page: str = "/a.md") -> Candidate:
    text = "- **" + entry_id + "** " + " ".join(["word"] * words)
    return Candidate(
        "claims", page_heading("A", page), GuidanceEntry("claim", page, entry_id, "w", text, count_tokens(text))
    )


def test_a_small_packet_is_delivered_whole() -> None:
    g = ga.build_guidance([_cand("C1", 5), _cand("C2", 5)], phase="plan", item_path="work/a")
    assert [e.id for e in g.entries] == ["C1", "C2"]
    assert g.warnings == ()
    assert g.tokens == count_tokens(g.rendered)


def test_a_packet_far_over_three_thousand_tokens_is_delivered_whole() -> None:
    g = ga.build_guidance([_cand("C1", 5000), _cand("C2", 5000), _cand("C3", 1)], phase="p", item_path="w")
    assert [e.id for e in g.entries] == ["C1", "C2", "C3"]
    assert g.tokens == count_tokens(g.rendered) > 3000
    assert g.warnings == ()


def test_caller_warnings_pass_through_unchanged() -> None:
    g = ga.build_guidance([_cand("C1", 5000)], phase="p", item_path="w", warnings=("no graph",))
    assert g.warnings == ("no graph",)


def test_write_guidance_writes_lf_utf8_and_creates_parents(tmp_path: Path) -> None:
    g = ga.build_guidance([_cand("C1", 3)], phase="plan", item_path="work/a")
    target = tmp_path / "deep" / "guidance-plan.md"
    assert ga.write_guidance(g, target) == target
    assert target.read_bytes() == g.rendered.encode("utf-8")
    assert b"\r\n" not in target.read_bytes()


def test_write_guidance_skips_an_empty_guidance(tmp_path: Path) -> None:
    g = ga.build_guidance([], phase="plan", item_path="work/a")
    assert ga.write_guidance(g, tmp_path / "g.md") is None
    assert not (tmp_path / "g.md").exists()


# -- the claims stream --------------------------------------------------------

PHASES = ("design", "plan", "execute", "finish")


def _row(page: str, row_id: str, claim: str, *, kind="claim", constrains: tuple[str, ...] = ()) -> ClaimRow:
    return ClaimRow(
        page=page,
        id=row_id,
        kind=kind,
        claim=claim,
        about=("pkg:o/r/a",),
        constrains=constrains,
        phases=PHASES,
        phase_source="derived",
        page_status="stable",
        superseded=False,
        superseded_by=None,
        tokens=3,
    )


def _page(root: Path, concept_id: str, fm: str, body: str) -> None:
    path = root / f"{concept_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{fm}---\n\n{body}", encoding="utf-8", newline="\n")


def test_selected_candidates_are_the_admitted_claims_in_rank_order() -> None:
    rows = [
        _row("adrs/walk", "D1", "walk walk", kind="decision", constrains=("a.py",)),
        _row("adrs/other", "D2", "other thing"),
        _row("gone/p", "C1", "walk the graph"),
    ]
    selection = select(rows, {"adrs/walk": "Walk"}, repo="r", stage="plan", query="walk walk")
    got = ga.selected_candidates(selection)
    assert [(c.entry.kind, c.entry.id) for c in got] == [("decision", "D1"), ("claim", "C1")]
    first = got[0]
    assert first.stream == "claims"
    assert first.group == "### [Walk](/adrs/walk.md)"
    assert first.entry.path == "/adrs/walk.md"
    assert first.entry.why == "text match"
    assert first.entry.text == "- **D1** walk walk _(constrains: `a.py`)_"
    assert got[1].group == "### [gone/p](/gone/p.md)"


# -- Task 4: the answered-ledger stream ---------------------------------------

EPIC = "work/epic-e"
LEAF = f"{EPIC}/children/feature-f"


def _item(
    root: Path,
    path: str,
    *,
    type="Feature",
    affects=("packages/a",),
    work_status="open",
    repo: str | None = "r",
    design: str | None = None,
    plan: str | None = None,
) -> None:
    """A work page; *design* and *plan* register `sources[]` ids of those names at a bundle-relative resource."""
    lines = "".join(f"  - {a}\n" for a in affects)
    registered = [(sid, res) for sid, res in (("design", design), ("plan", plan)) if res is not None]
    sources = "".join(f"  - id: {sid}\n    resource: /{res}\n" for sid, res in registered)
    _page(
        root,
        path,
        f"type: {type}\ntitle: T {path}\ndescription: d\nstatus: stable\nwork_status: {work_status}\n"
        f"phase: plan\neffort: medium\nopened: 2026-09-01\nupdated: 2026-09-01\n"
        + (f"repo: {repo}\n" if repo is not None else "")
        + (f"sources:\n{sources}" if sources else "")
        + (f"affects:\n{lines}" if affects else "affects: []\n"),
        "## Plan\n",
    )


def _ledger(root: Path, owner: str, body: str) -> None:
    path = root / owner / "references" / "00-decisions.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Decisions\n\n" + body, encoding="utf-8", newline="\n")


def _answered(n: int, q: str, answer: str | None = "Yes.") -> str:
    prose = f"\n**Answer:** {answer}\n\n**Rationale:** because.\n" if answer else "\n**Rationale:** only.\n"
    return f"## D-{n:03d} — {q}\nstatus: answered\n{prose}\n"


def _ledger_world(root: Path, epic_type: str = "Feature"):
    _item(root, EPIC, type=epic_type)
    _item(root, LEAF)
    _item(root, "work/feature-overlap", affects=("packages/a/sub/",))
    _item(root, "work/feature-other-repo", repo="ui")
    _item(root, "work/feature-done", work_status="resolved")
    _item(root, "work/feature-disjoint", affects=("packages/b",))
    _ledger(root, LEAF, _answered(1, "Own?"))
    _ledger(
        root,
        EPIC,
        _answered(1, "Epic?") + "## D-002 — Still open?\nstatus: open\n\n" + _answered(3, "No answer?", None),
    )
    for owner in ("work/feature-overlap", "work/feature-other-repo", "work/feature-done", "work/feature-disjoint"):
        _ledger(root, owner, _answered(1, f"{owner}?"))
    bundle = load_bundle(root, ignore=IGNORE)
    items = tuple(load_items(bundle))
    return bundle, items, next(i for i in items if i.path == LEAF)


def test_the_covered_epic_ledger_is_skipped(tmp_path: Path) -> None:
    bundle, items, leaf = _ledger_world(tmp_path, epic_type="Epic")
    got, warnings = ga.ledger_candidates(bundle.root, items, leaf)
    assert [(c.entry.path, c.entry.why) for c in got] == [
        (f"/{LEAF}/references/00-decisions.md", "own ledger"),
        ("/work/feature-overlap/references/00-decisions.md", "affects overlap with work/feature-overlap"),
    ]
    assert warnings == ()  # the missing-answer entry lived in the epic ledger


def test_the_covered_epic_does_not_return_through_affects_overlap(tmp_path: Path) -> None:
    _item(tmp_path, EPIC, type="Epic", affects=("packages/a",))  # non-terminal, overlapping affects
    _item(tmp_path, LEAF)
    _ledger(tmp_path, EPIC, _answered(1, "Epic?"))
    bundle = load_bundle(tmp_path, ignore=IGNORE)
    items = tuple(load_items(bundle))
    leaf = next(i for i in items if i.path == LEAF)
    got, _ = ga.ledger_candidates(bundle.root, items, leaf)
    assert [c.entry.path for c in got] == []


def test_an_outer_epic_above_the_covered_one_still_contributes(tmp_path: Path) -> None:
    outer = "work/epic-o"
    inner = f"{outer}/children/epic-i"
    leaf_path = f"{inner}/children/feature-l"
    _item(tmp_path, outer, type="Epic", affects=())
    _item(tmp_path, inner, type="Epic", affects=())
    _item(tmp_path, leaf_path)
    _ledger(tmp_path, outer, _answered(1, "Outer?"))
    _ledger(tmp_path, inner, _answered(1, "Inner?"))
    bundle = load_bundle(tmp_path, ignore=IGNORE)
    items = tuple(load_items(bundle))
    got, _ = ga.ledger_candidates(bundle.root, items, next(i for i in items if i.path == leaf_path))
    assert [(c.entry.path, c.entry.why) for c in got] == [(f"/{outer}/references/00-decisions.md", "ancestor ledger")]


def test_ledgers_are_own_then_ancestors_then_overlapping_items(tmp_path: Path) -> None:
    bundle, items, leaf = _ledger_world(tmp_path)
    got, warnings = ga.ledger_candidates(bundle.root, items, leaf)
    assert [(c.entry.path, c.entry.id, c.entry.why) for c in got] == [
        (f"/{LEAF}/references/00-decisions.md", "D-001", "own ledger"),
        (f"/{EPIC}/references/00-decisions.md", "D-001", "ancestor ledger"),
        ("/work/feature-overlap/references/00-decisions.md", "D-001", "affects overlap with work/feature-overlap"),
    ]
    assert got[0].stream == "ledger" and got[0].entry.kind == "ledger"
    assert got[0].entry.text == "- **D-001** Own? — Yes."
    assert got[0].group == f"### [T {LEAF}](/{LEAF}/references/00-decisions.md)"
    assert warnings == (ga.MISSING_ANSWER_WARNING.format(count=1),)


def test_overlap_compares_resolved_repos_so_an_inherited_repo_counts(tmp_path: Path) -> None:
    _item(tmp_path, "work/epic-g", type="Epic", affects=())
    _item(tmp_path, "work/epic-g/children/feature-h", repo=None)
    _item(tmp_path, "work/epic-u", type="Epic", affects=(), repo="ui")
    _item(tmp_path, "work/epic-u/children/feature-v", repo=None)
    _item(tmp_path, "work/feature-leaf")
    for owner in ("work/epic-g/children/feature-h", "work/epic-u/children/feature-v"):
        _ledger(tmp_path, owner, _answered(1, f"{owner}?"))
    bundle = load_bundle(tmp_path, ignore=IGNORE)
    items = tuple(load_items(bundle))
    leaf = next(i for i in items if i.path == "work/feature-leaf")
    got, _ = ga.ledger_candidates(bundle.root, items, leaf)
    assert [c.entry.why for c in got] == ["affects overlap with work/epic-g/children/feature-h"]


def test_workspace_only_items_never_overlap_in_the_ledger_stream(tmp_path: Path) -> None:
    _item(tmp_path, "work/feature-ws-a", affects=("gw:workspace",))
    _item(tmp_path, "work/feature-ws-b", affects=("gw:workspace",))
    _ledger(tmp_path, "work/feature-ws-b", _answered(1, "B?"))
    bundle = load_bundle(tmp_path, ignore=IGNORE)
    items = tuple(load_items(bundle))
    leaf = next(i for i in items if i.path == "work/feature-ws-a")
    got, _ = ga.ledger_candidates(bundle.root, items, leaf)
    assert got == []


def test_an_absent_ledger_is_empty_not_an_error(tmp_path: Path) -> None:
    _item(tmp_path, "work/feature-lonely")
    bundle = load_bundle(tmp_path, ignore=IGNORE)
    items = tuple(load_items(bundle))
    assert ga.ledger_candidates(bundle.root, items, items[0]) == ([], ())


# -- Task 5: assemble_guidance ------------------------------------------------


def _ws(tmp_path: Path) -> WorkspaceLayout:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    return apply_init(plan_init(repo / ".works", today=date(2026, 9, 25), topic="G")).layout


def _load(layout: WorkspaceLayout):
    bundle = load_bundle(layout.bundle_dir, ignore=IGNORE)
    items = tuple(load_items(bundle))
    return bundle, items, next(i for i in items if i.path == LEAF)


DESIGN = f"{LEAF}/references/spec.md"  # a configured artifact name, found through `sources[]`
WALK = "The walker parses tokens from every source file."


PLAN = f"{LEAF}/references/steps.md"  # a configured plan name, found through `sources[]`
PLAN_TEXT = "Rewrite `packages/gw-pipeline/src/walker.py` and `docs/guide/intro.md` first."


def _write(layout: WorkspaceLayout, resource: str, text: str | None) -> None:
    if text is not None:
        path = layout.bundle_dir / resource
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def _design(layout: WorkspaceLayout, text: str | None = WALK, *, repo: str | None = "r") -> None:
    """Register the leaf's design document; write it unless *text* is `None`."""
    _item(layout.bundle_dir, LEAF, repo=repo, design=DESIGN)
    _write(layout, DESIGN, text)


def _documents(layout: WorkspaceLayout, *, design: str | None = None, plan: str | None = None) -> None:
    """Register and write whichever of design and plan is given; `None` registers nothing."""
    _item(
        layout.bundle_dir,
        LEAF,
        design=DESIGN if design is not None else None,
        plan=PLAN if plan is not None else None,
    )
    _write(layout, DESIGN, design)
    _write(layout, PLAN, plan)


def _claims(layout: WorkspaceLayout, *claims: tuple[str, str]) -> None:
    body = "".join(f"  - id: {cid}\n    claim: {text}\n    about: [pkg:o/r/a]\n" for cid, text in claims)
    _page(layout.bundle_dir, "explanations/a", f"type: Explanation\ntitle: A\nstatus: stable\nclaims:\n{body}", "# A\n")


def _assemble(layout: WorkspaceLayout, phase: str = "plan") -> ga.Guidance:
    bundle, items, leaf = _load(layout)
    return ga.assemble_guidance(layout, bundle, items, leaf, phase=phase)


def _notes(g: ga.Guidance) -> tuple[str, ...]:
    """The warnings other than the ledger world's one answer-less decision."""
    return tuple(w for w in g.warnings if w != ga.MISSING_ANSWER_WARNING.format(count=1))


def _claims_cache_untouched(layout: WorkspaceLayout) -> bool:
    return not (layout.cache_dir / "claims").exists()


@pytest.mark.parametrize("phase", ["plan", "execute"])
def test_the_claim_matching_the_design_is_selected_without_a_code_graph(tmp_path: Path, phase: str) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."), ("C2", "Unrelated cheese."))
    g = _assemble(layout, phase)
    assert [(e.kind, e.path, e.id, e.why) for e in g.entries[:1]] == [
        ("claim", "/explanations/a.md", "C1", "text match")
    ]
    assert [e.kind for e in g.entries] == ["claim", "ledger", "ledger", "ledger"]
    assert _notes(g) == ()
    assert g.selection is not None
    assert g.selection.query.endswith("\n" + WALK)
    assert [(c.row.id, c.admitted) for c in g.selection.candidates] == [("C1", True), ("C2", False)]
    assert (layout.cache_dir / "claims" / "manifest.json").exists()


@pytest.mark.parametrize("phase", ["design", "finish"])
def test_design_and_finish_select_nothing_and_still_send_ledgers(tmp_path: Path, phase: str) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."))
    g = _assemble(layout, phase)
    assert g.selection is None and _notes(g) == ()
    assert [e.kind for e in g.entries] == ["ledger", "ledger", "ledger"]
    assert _claims_cache_untouched(layout)


def test_an_item_without_a_design_selects_nothing_with_one_warning(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _claims(layout, ("C1", "The walker parses tokens."))
    g = _assemble(layout)
    assert g.selection is None
    assert _notes(g) == (ga.NO_TEXT_WARNING,)
    assert [e.kind for e in g.entries] == ["ledger", "ledger", "ledger"]
    assert _claims_cache_untouched(layout)


@pytest.mark.parametrize(
    ("text", "problem"),
    [(None, "could not be read"), ("  \n", "is blank")],
)
def test_a_missing_or_blank_design_counts_as_absent_and_is_named(
    tmp_path: Path, text: str | None, problem: str
) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout, text)
    g = _assemble(layout)
    assert g.selection is None
    assert _notes(g) == (f"{ga.NO_TEXT_WARNING} (design document /{DESIGN} {problem})",)
    assert len(g.entries) == 3


def test_an_undecodable_design_counts_as_absent_and_is_named(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    (layout.bundle_dir / DESIGN).write_bytes(b"\xff\xfe not utf-8")
    g = _assemble(layout)
    assert _notes(g) == (f"{ga.NO_TEXT_WARNING} (design document /{DESIGN} could not be read)",)
    assert len(g.entries) == 3


PATHS = "docs/guide/intro.md packages/gw-pipeline/src/walker.py"  # the plan's paths, sorted and unique


def _query(layout: WorkspaceLayout, phase: str) -> tuple[str, str]:
    """The stage query's item front and its document part."""
    g = _assemble(layout, phase)
    assert g.selection is not None
    front, _, documents = g.selection.query.partition("\n")
    assert front.startswith("T work/epic-e/children/feature-f d ") and front.endswith(" Feature packages/a")
    return front, documents


@pytest.mark.parametrize(
    ("phase", "design", "plan", "documents"),
    [
        ("plan", WALK, PLAN_TEXT, WALK),
        ("execute", WALK, PLAN_TEXT, f"{WALK}\n{PATHS}"),
        ("execute", WALK, "No files named.", WALK),
        ("plan", None, PLAN_TEXT, PLAN_TEXT),
        ("execute", None, PLAN_TEXT, PLAN_TEXT),
    ],
)
def test_the_stage_query_follows_the_documents_the_item_has(
    tmp_path: Path, phase: str, design: str | None, plan: str, documents: str
) -> None:
    layout = _ws(tmp_path)
    _claims(layout, ("C1", "The walker parses tokens."))
    _documents(layout, design=design, plan=plan)
    assert _query(layout, phase)[1] == documents


def test_an_item_with_neither_document_selects_nothing_at_either_stage(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _claims(layout, ("C1", "The walker parses tokens."))
    _documents(layout)
    for phase in ("plan", "execute"):
        g = _assemble(layout, phase)
        assert g.selection is None and _notes(g) == (ga.NO_TEXT_WARNING,)


@pytest.mark.parametrize("bad", [None, "  \n", b"\xff\xfe"])
def test_a_plan_stands_in_for_an_unusable_design(tmp_path: Path, bad: str | bytes | None) -> None:
    layout = _ws(tmp_path)
    _claims(layout, ("C1", "The walker parses tokens."))
    _documents(layout, design=bad if isinstance(bad, str) else "x", plan=PLAN_TEXT)
    if bad is None:
        (layout.bundle_dir / DESIGN).unlink()
    elif isinstance(bad, bytes):
        (layout.bundle_dir / DESIGN).write_bytes(bad)
    assert _query(layout, "execute")[1] == PLAN_TEXT
    assert _notes(_assemble(layout, "execute")) == ()


@pytest.mark.parametrize("bad", [None, "  \n", b"\xff\xfe"])
def test_an_unusable_plan_beside_a_design_only_loses_its_paths(tmp_path: Path, bad: str | bytes | None) -> None:
    layout = _ws(tmp_path)
    _claims(layout, ("C1", "The walker parses tokens."))
    _documents(layout, design=WALK, plan=bad if isinstance(bad, str) else "x")
    if bad is None:
        (layout.bundle_dir / PLAN).unlink()
    elif isinstance(bad, bytes):
        (layout.bundle_dir / PLAN).write_bytes(bad)
    assert _query(layout, "execute")[1] == WALK
    assert _notes(_assemble(layout, "execute")) == ()


def test_the_warning_names_every_registered_document_that_could_not_be_read(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _documents(layout, design="x", plan="x")
    (layout.bundle_dir / DESIGN).unlink()
    (layout.bundle_dir / PLAN).write_text("\n", encoding="utf-8")
    g = _assemble(layout)
    assert g.selection is None
    assert _notes(g) == (
        f"{ga.NO_TEXT_WARNING} (design document /{DESIGN} could not be read; plan document /{PLAN} is blank)",
    )
    assert len(g.entries) == 3  # ledger decisions are still sent


def test_only_the_registered_plan_is_read_never_ticket_files_beside_it(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _claims(layout, ("C1", "The walker parses tokens."))
    _documents(layout, plan=PLAN_TEXT)
    _write(layout, f"{LEAF}/references/tickets/01-x.md", "Ticket mentions `a/b/ticket_only.py` and zebras.")
    assert _query(layout, "execute")[1] == PLAN_TEXT


def test_a_design_outside_the_bundle_counts_as_absent(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _item(layout.bundle_dir, LEAF, design="../outside.md")
    g = _assemble(layout)
    assert g.selection is None and len(_notes(g)) == 1 and "could not be read" in _notes(g)[0]


def test_no_resolved_repository_warns_once_and_keeps_ledgers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    monkeypatch.setattr(ga, "_item_repo", lambda *a: (None, None))
    g = _assemble(layout)
    assert g.selection is None and _notes(g) == (ga.NO_REPO_WARNING,)
    assert len(g.entries) == 3 and _claims_cache_untouched(layout)


def test_a_repo_less_item_in_a_multi_repo_workspace_warns_once(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    text = layout.manifest_path.read_text(encoding="utf-8")
    two = text.replace('  "repo":\n    path: ".."\n', '  "r":\n    path: ".."\n  "ui":\n    path: "../ui"\n')
    assert two != text
    layout.manifest_path.write_text(two, encoding="utf-8", newline="\n")
    _item(layout.bundle_dir, EPIC, type="Epic", repo=None)
    _design(layout, repo=None)
    g = _assemble(layout)
    assert g.warnings == (
        "the work item and its ancestors set no `repo:` and the workspace declares 2 repositories (r, ui); "
        "set `repo:` to choose one",
    )
    assert g.selection is None


def test_the_repository_is_inherited_from_the_nearest_ancestor(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _item(layout.bundle_dir, EPIC, type="Epic")
    _design(layout, repo=None)
    _claims(layout, ("C1", "The walker parses tokens."))
    g = _assemble(layout)
    assert [e.id for e in g.entries] == ["C1"]


def test_a_malformed_workspace_manifest_degrades_to_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)

    def bad(*a):
        raise WorkspaceConfigError("workspace.yaml is malformed")

    monkeypatch.setattr(ga, "_item_repo", bad)
    g = _assemble(layout)
    assert _notes(g) == ("repository unresolved: workspace.yaml is malformed; claims skipped",)
    assert len(g.entries) == 3


def test_a_claims_index_os_error_drops_only_claims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)

    def boom(*a, **k):
        raise OSError("cache ro")

    monkeypatch.setattr(ga, "refresh_claims", boom)
    g = _assemble(layout)
    assert _notes(g) == ("claims index unavailable: cache ro; claims skipped",)
    assert g.selection is None and {e.kind for e in g.entries} == {"ledger"}


def test_malformed_claim_entries_are_counted_in_one_warning(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _page(
        layout.bundle_dir,
        "explanations/a",
        "type: Explanation\ntitle: A\nstatus: stable\nclaims:\n  - id: C1\n    claim: The walker parses tokens.\n"
        "    about: [pkg:o/r/a]\n  - not a mapping\n",
        "# A\n",
    )
    g = _assemble(layout)
    assert _notes(g) == (ga.SKIPPED_CLAIMS_WARNING.format(count=1),)
    assert g.entries[0].id == "C1"


def test_an_unreadable_ledger_drops_only_ledgers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."))

    def boom(*a, **k):
        raise OSError("ledger locked")

    monkeypatch.setattr(ga, "ledger_candidates", boom)
    g = _assemble(layout)
    assert g.warnings == ("decision ledgers unreadable: ledger locked; ledger decisions skipped",)
    assert [e.id for e in g.entries] == ["C1"]


def test_two_runs_are_byte_identical(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."), ("C2", "Walker tokens."), ("C3", "Tokens again."))
    first, second = _assemble(layout), _assemble(layout)
    assert first.rendered == second.rendered and first.rendered
    assert first.selection == second.selection


def test_a_tokenizer_failure_is_not_reported_as_a_read_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)

    def no_tokenizer(text: str) -> int:
        raise OSError("ProxyError")

    monkeypatch.setattr(ga, "count_tokens", no_tokenizer)
    with pytest.raises(ga.TokenizerUnavailable, match="token counting failed: ProxyError") as caught:
        _assemble(layout)
    assert isinstance(caught.value, ValueError) and not isinstance(caught.value, OSError)


def test_an_undecodable_ledger_is_reported_and_the_others_still_run(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    ledger = layout.bundle_dir / LEAF / "references" / "00-decisions.md"
    ledger.write_bytes(b"# Decisions\n\n\xff\xfe bad\n")
    bundle, items, leaf = _load(layout)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    damaged = [w for w in g.warnings if w.startswith("decision ledgers unreadable: ")]
    assert len(damaged) == 1
    assert str(ledger) in damaged[0]
    assert [e.kind for e in g.entries] == ["ledger", "ledger"]


def test_a_damaged_ledger_keeps_its_recovered_entries(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    ledger = layout.bundle_dir / LEAF / "references" / "00-decisions.md"
    ledger.write_bytes(ledger.read_bytes() + b"\ncaf\xe9\n")
    bundle, items, leaf = _load(layout)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    assert any(w.startswith("decision ledgers unreadable: ") for w in g.warnings)
    assert [e.kind for e in g.entries] == ["ledger", "ledger", "ledger"]


def test_a_ledger_that_cannot_be_read_drops_only_ledgers(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    ledger = layout.bundle_dir / LEAF / "references" / "00-decisions.md"
    ledger.unlink()
    ledger.mkdir()
    bundle, items, leaf = _load(layout)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    assert any(w.startswith("decision ledgers unreadable: ") for w in g.warnings)
    assert g.entries == ()


def test_an_archived_overlapping_item_contributes_no_ledger(tmp_path: Path) -> None:
    _item(tmp_path, "work/_archive/feature-old")
    _ledger(tmp_path, "work/_archive/feature-old", _answered(1, "Old?"))
    _item(tmp_path, "work/feature-live")
    _ledger(tmp_path, "work/feature-live", _answered(1, "Live?"))
    _item(tmp_path, "work/feature-leaf")
    bundle = load_bundle(tmp_path, ignore=IGNORE)
    items = tuple(load_items(bundle))
    assert next(i for i in items if i.path == "work/_archive/feature-old").archived
    leaf = next(i for i in items if i.path == "work/feature-leaf")
    got, _ = ga.ledger_candidates(bundle.root, items, leaf)
    assert [c.entry.why for c in got] == ["affects overlap with work/feature-live"]


def test_ledger_overlap_falls_back_to_the_given_repo_on_both_sides(tmp_path: Path) -> None:
    _item(tmp_path, "work/feature-norepo", repo=None)
    _ledger(tmp_path, "work/feature-norepo", _answered(1, "No repo?"))
    _item(tmp_path, "work/feature-leaf")
    bundle = load_bundle(tmp_path, ignore=IGNORE)
    items = tuple(load_items(bundle))
    leaf = next(i for i in items if i.path == "work/feature-leaf")
    assert ga.ledger_candidates(bundle.root, items, leaf)[0] == []
    got, _ = ga.ledger_candidates(bundle.root, items, leaf, fallback_repo="r")
    assert [c.entry.why for c in got] == ["affects overlap with work/feature-norepo"]
    assert ga.ledger_candidates(bundle.root, items, leaf, fallback_repo="ui")[0] == []


def _declare_sole_repo(layout: WorkspaceLayout, name: str) -> None:
    text = layout.manifest_path.read_text(encoding="utf-8")
    assert '  "repo":\n' in text
    layout.manifest_path.write_text(text.replace('  "repo":\n', f'  "{name}":\n'), encoding="utf-8", newline="\n")


def test_assembly_overlaps_a_repo_less_item_with_the_sole_declared_repo(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _declare_sole_repo(layout, "r")
    _item(layout.bundle_dir, LEAF.replace("/children/feature-f", ""), type="Epic")
    _item(layout.bundle_dir, LEAF)
    _item(layout.bundle_dir, "work/feature-norepo", repo=None)
    _ledger(layout.bundle_dir, "work/feature-norepo", _answered(1, "No repo?"))
    bundle, items, leaf = _load(layout)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    assert [(e.kind, e.why) for e in g.entries] == [("ledger", "affects overlap with work/feature-norepo")]


def test_an_unreadable_manifest_drops_only_the_overlap_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    bundle, items, leaf = _load(layout)

    def bad(*a):
        raise WorkspaceConfigError("workspace.yaml is malformed")

    monkeypatch.setattr(ga, "declared_repositories", bad)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    assert not any("malformed" in w for w in g.warnings)
    assert len(g.entries) == 3
