"""Guidance assembly: whole delivery, claims and ledger streams, degradation."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from gw_kernel.guidance.claims import ClaimRow
from gw_kernel.workspace.errors import WorkspaceConfigError
from gw_kernel.workspace.init import apply_init, plan_init
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_pipeline.guidance import assembly as ga
from gw_pipeline.guidance.render import JUDGED_SENTENCE, NOT_JUDGED_SENTENCE, Candidate, GuidanceEntry
from gw_pipeline.guidance.selection import select
from okf_io import load_bundle
from tokens_io import count_tokens
from work_tracker_okf.items import IGNORE, load_items


def _cand(entry_id: str, words: int, page: str = "/a.md") -> Candidate:
    text = "- " + " ".join(["word"] * words) + f" ([A]({page}), {entry_id})"
    return Candidate("selected", None, GuidanceEntry("claim", page, entry_id, "w", text, count_tokens(text)))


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
    assert first.stream == "selected" and first.group is None
    assert first.entry.path == "/adrs/walk.md"
    assert first.entry.why == "text match"
    assert first.entry.text == "- walk walk _(constrains: `a.py`)_ ([Walk](/adrs/walk.md), D1)"
    assert got[1].entry.text == "- walk the graph ([gone/p](/gone/p.md), C1)"
    assert {c.entry.score for c in got} == {None}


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
    assert [(e.kind, e.path, e.id, e.why) for e in g.entries[2:]] == [
        ("claim", "/explanations/a.md", "C1", "text match")
    ]
    assert [e.kind for e in g.entries] == ["ledger", "ledger", "claim"]
    assert g.judged is False and {e.score for e in g.entries} == {None}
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
    assert g.judged is None
    assert [e.kind for e in g.entries] == ["ledger", "ledger"]
    assert _claims_cache_untouched(layout)


def test_an_item_without_a_design_selects_nothing_with_one_warning(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _claims(layout, ("C1", "The walker parses tokens."))
    g = _assemble(layout)
    assert g.selection is None
    assert _notes(g) == (ga.NO_TEXT_WARNING,)
    assert [e.kind for e in g.entries] == ["ledger", "ledger"]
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
    assert len(g.entries) == 2


def test_an_undecodable_design_counts_as_absent_and_is_named(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    (layout.bundle_dir / DESIGN).write_bytes(b"\xff\xfe not utf-8")
    g = _assemble(layout)
    assert _notes(g) == (f"{ga.NO_TEXT_WARNING} (design document /{DESIGN} could not be read)",)
    assert len(g.entries) == 2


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
    assert len(g.entries) == 2  # ledger decisions are still sent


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
    assert len(g.entries) == 2 and _claims_cache_untouched(layout)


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
    assert len(g.entries) == 2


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
    assert g.entries[-1].id == "C1"


def test_two_runs_are_byte_identical(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."), ("C2", "Walker tokens."), ("C3", "Tokens again."))
    first, second = _assemble(layout), _assemble(layout)
    assert first.rendered == second.rendered and first.rendered
    assert first.selection == second.selection


def test_without_a_token_counter_guidance_is_sent_with_no_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."))
    calls: list[str] = []

    def no_tokenizer(text: str) -> int:
        calls.append(text)
        raise OSError("ProxyError")

    monkeypatch.setattr(ga, "count_tokens", no_tokenizer)
    g = _assemble(layout)
    assert [e.kind for e in g.entries] == ["ledger", "ledger", "claim"]
    assert {e.tokens for e in g.entries} == {None} and g.tokens is None
    assert g.rendered and ", C1)" in g.rendered
    assert _notes(g) == (ga.TOKENS_UNAVAILABLE_WARNING.format(cause="ProxyError"),)
    assert len(calls) == 1  # no further count is tried once one failed


def test_a_counter_that_fails_partway_leaves_no_entry_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."))
    calls: list[str] = []

    def flaky(text: str) -> int:
        calls.append(text)
        if len(calls) > 1:
            raise ValueError("encoding vanished")
        return 1

    monkeypatch.setattr(ga, "count_tokens", flaky)
    g = _assemble(layout)
    assert len(g.entries) == 3 and {e.tokens for e in g.entries} == {None} and g.tokens is None
    assert _notes(g) == (ga.TOKENS_UNAVAILABLE_WARNING.format(cause="encoding vanished"),)


def test_the_whole_render_failing_to_count_drops_every_count() -> None:
    counter = ga.TokenCounter()
    counter.failure = "late"
    g = ga.build_guidance([_cand("C1", 3)], phase="plan", item_path="work/a", count=counter)
    assert g.entries[0].tokens is None and g.tokens is None
    assert g.warnings == (ga.TOKENS_UNAVAILABLE_WARNING.format(cause="late"),)


def test_an_undecodable_ledger_is_named_and_the_others_still_run(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    ledger = layout.bundle_dir / LEAF / "references" / "00-decisions.md"
    ledger.write_bytes(b"# Decisions\n\n\xff\xfe bad\n")
    bundle, items, leaf = _load(layout)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    damaged = [w for w in g.warnings if "not valid UTF-8" in w]
    assert len(damaged) == 1
    assert damaged[0].startswith(f"decision ledger /{LEAF}/references/00-decisions.md: ")
    assert str(ledger) in damaged[0]
    assert [(e.kind, e.why) for e in g.entries] == [("ledger", "ancestor ledger")]


def test_a_damaged_ledger_keeps_its_recovered_entries(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    ledger = layout.bundle_dir / LEAF / "references" / "00-decisions.md"
    ledger.write_bytes(ledger.read_bytes() + b"\ncaf\xe9\n")
    bundle, items, leaf = _load(layout)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    assert any("not valid UTF-8" in w for w in g.warnings)
    assert [e.why for e in g.entries] == ["own ledger", "ancestor ledger"]


def test_a_ledger_that_cannot_be_read_drops_only_that_ledger(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    ledger = layout.bundle_dir / LEAF / "references" / "00-decisions.md"
    ledger.unlink()
    ledger.mkdir()
    bundle, items, leaf = _load(layout)
    g = ga.assemble_guidance(layout, bundle, items, leaf, phase="plan")
    unreadable = [w for w in g.warnings if "unreadable" in w]
    assert len(unreadable) == 1
    assert unreadable[0].startswith(f"decision ledger /{LEAF}/references/00-decisions.md unreadable: ")
    assert [(e.kind, e.why) for e in g.entries] == [("ledger", "ancestor ledger")]


# -- judged and the written packet --------------------------------------------


def test_judged_is_null_whenever_selection_did_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _claims(layout, ("C1", "The walker parses tokens."))
    assert _assemble(layout).judged is None  # no design or plan
    _design(layout)
    monkeypatch.setattr(ga, "_item_repo", lambda *a: (None, None))
    assert _assemble(layout).judged is None  # no repository
    monkeypatch.undo()

    def boom(*a, **k):
        raise OSError("cache ro")

    monkeypatch.setattr(ga, "refresh_claims", boom)
    assert _assemble(layout).judged is None  # claims index unavailable


def test_judged_is_false_when_selection_ran_and_admitted_nothing(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _design(layout)
    _claims(layout, ("C1", "Unrelated cheese."))
    g = _assemble(layout)
    assert g.selection is not None and not g.selection.admitted
    assert g.judged is False and g.entries == ()


def test_build_guidance_passes_judged_to_the_packet() -> None:
    g = ga.build_guidance([_cand("C1", 3)], phase="plan", item_path="work/a", judged=False)
    assert g.judged is False and NOT_JUDGED_SENTENCE in g.rendered
    assert ga.build_guidance([], phase="plan", item_path="work/a").judged is None


def test_the_written_plan_packet_has_the_settled_shape(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, ("C1", "The walker parses tokens."), ("C2", "Unrelated cheese."))
    target = layout.bundle_dir / LEAF / "references" / "guidance-plan.md"
    assert ga.write_guidance(_assemble(layout), target) == target
    assert target.read_text(encoding="utf-8") == (
        f"# Guidance packet: plan: {LEAF}\n\n"
        "## Decisions that apply to this item\n\n"
        "These were decided for this item or an ancestor. Follow them.\n\n"
        f"### [T {LEAF}](/{LEAF}/references/00-decisions.md)\n\n"
        "- **D-001** Own? **Answer:** Yes.\n\n"
        f"### [T {EPIC}](/{EPIC}/references/00-decisions.md)\n\n"
        "- **D-001** Epic? **Answer:** Yes.\n\n"
        "## Selected claims and decisions\n\n"
        f"{NOT_JUDGED_SENTENCE}\n\n"
        "- The walker parses tokens. ([A](/explanations/a.md), C1)\n"
    )


# -- the hosted judge ----------------------------------------------------------

KEY = {"AI_GATEWAY_API_KEY": "k"}


class _Sender:
    """A fake judge sender scoring each entry by a word in its text; records every body."""

    def __init__(self, scores: dict[str, float] | None = None, *, fail: Exception | None = None) -> None:
        self.scores = scores or {}
        self.fail = fail
        self.bodies: list[dict[str, object]] = []

    def __call__(self, body: dict[str, object], api_key: str, timeout: float) -> object:
        self.bodies.append(body)
        if self.fail is not None:
            raise self.fail
        questions = body["questions"]
        assert isinstance(questions, dict)
        answers = {}
        for key, question in questions.items():
            text = question["instructions"]
            score = next((value for word, value in self.scores.items() if word in text), 0.1)
            answers[key] = {"type": "noul", "noul": score}
        return {"answers": answers, "usage": {"input_tokens": 100}, "provider_metadata": {"gateway": {"cost": "0.5"}}}


def _judged(
    layout: WorkspaceLayout,
    sender: _Sender,
    phase: str = "plan",
    environ: dict[str, str] | None = None,
) -> ga.Guidance:
    bundle, items, leaf = _load(layout)
    records, log = layout.cache_dir / "guidance" / "records", layout.cache_dir / "guidance" / "log.jsonl"
    request = ga.JudgeRequest(KEY if environ is None else environ, sender=sender)
    return ga.assemble_guidance(
        layout, bundle, items, leaf, phase=phase, records_dir=records, log_path=log, judge=request
    )


def _log(layout: WorkspaceLayout) -> list[dict[str, object]]:
    path = layout.cache_dir / "guidance" / "log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _record_file(layout: WorkspaceLayout, phase: str = "plan") -> Path:
    return layout.cache_dir / "guidance" / "records" / LEAF / f"{phase}.json"


FIVE = (
    ("C1", "The walker parses tokens."),
    ("C2", "The walker skips files."),
    ("C3", "The walker emits tokens."),
    ("C4", "The walker parses source."),
    ("C5", "Unrelated cheese."),
)


@pytest.mark.parametrize("phase", ["plan", "execute"])
def test_the_judge_admits_by_score_with_scores_and_the_judged_marker(tmp_path: Path, phase: str) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, *FIVE)
    sender = _Sender({"cheese": 0.9, "skips": 0.65, "emits": 0.6499, "parses source": 0.7})
    g = _judged(layout, sender, phase)
    selected = [e for e in g.entries if e.kind != "ledger"]
    assert [(e.id, e.score, e.why) for e in selected] == [
        ("C5", 0.9, "judged"),
        ("C4", 0.7, "judged"),
        ("C2", 0.65, "judged"),
    ]
    assert [e.kind for e in g.entries[:2]] == ["ledger", "ledger"]
    assert g.judged is True and g.reused is False
    assert JUDGED_SENTENCE in g.rendered and NOT_JUDGED_SENTENCE not in g.rendered
    body = sender.bodies[0]
    assert body["state"]["stage"].startswith(f"{phase}: ")  # type: ignore[index]
    assert len(body["questions"]) == 5  # type: ignore[arg-type]
    assert "(A) Unrelated cheese." in str(body["questions"])  # a zero text-match candidate is scored too
    assert _notes(g) == ()


def test_a_judged_record_keeps_both_scores_and_is_reused(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _design(layout)
    _claims(layout, *FIVE)
    sender = _Sender({"cheese": 0.9})
    first = _judged(layout, sender)
    record = json.loads(_record_file(layout).read_text(encoding="utf-8"))
    assert (record["mode"], record["judged"]) == ("judged", True)
    assert record["admitted"][0]["id"] == "C5" and record["admitted"][0]["score"] == 0.9
    by_id = {c["id"]: c for c in record["candidates"]}
    assert by_id["C5"]["jev_score"] == 0.9 and by_id["C5"]["text_score"] == 0.0 and by_id["C5"]["admitted"]
    assert by_id["C1"]["jev_score"] == 0.1 and by_id["C1"]["text_score"] > 0 and not by_id["C1"]["admitted"]
    second = _judged(layout, sender)
    assert len(sender.bodies) == 1  # reused, not judged again
    assert second.reused is True and second.judged is True and second.entries == first.entries
    (line,) = _log(layout)
    assert line["judge_model"] == "typesafe-ai/jev-1.14.0" and line["judge_outcome"] == "judged"
    assert (line["judge_retries"], line["judge_input_tokens"], line["judge_cost"]) == (0, 100, 0.5)
    assert line["judge_failure"] is False and line["mode"] == "judged" and line["judged"] is True


def test_nothing_above_the_floor_is_a_judged_empty_result_and_is_kept(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _design(layout)
    _claims(layout, *FIVE)
    sender = _Sender()
    g = _judged(layout, sender)
    assert g.judged is True and g.entries == () and g.rendered == ""
    assert _judged(layout, sender).reused is True and len(sender.bodies) == 1


def test_no_key_sends_the_offline_top_three_and_is_not_kept(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, *FIVE)
    sender = _Sender({"cheese": 0.9})
    g = _judged(layout, sender, environ={"AI_GATEWAY_API_KEY": ""})
    assert sender.bodies == []
    assert g.judged is False and [e.why for e in g.entries if e.kind != "ledger"] == ["text match"] * 3
    assert [e.kind for e in g.entries[:2]] == ["ledger", "ledger"]
    assert ga.JUDGE_SKIPPED_WARNING in g.warnings
    assert ga.JUDGE_SKIPPED_WARNING == (
        "judge skipped: AI_GATEWAY_API_KEY is not set; sent the offline top 3, not judged "
        "(set workflow.guidance.judge: false in the local workflow file to stop this)"
    )
    assert not _record_file(layout).exists()
    (line,) = _log(layout)
    assert (line["judge_outcome"], line["judge_failure"], line["judged"]) == ("skipped: no key", True, False)
    assert _judged(layout, sender, environ={}).reused is False  # tried again next run


def test_a_failed_judge_falls_back_with_the_reason_and_is_tried_again(tmp_path: Path) -> None:
    from gw_pipeline.guidance.judge import SendError

    layout = _ws(tmp_path)
    _ledger_world(layout.bundle_dir)
    _design(layout)
    _claims(layout, *FIVE)
    failing = _Sender(fail=SendError("http 503", retryable=True))
    g = _judged(layout, failing)
    assert len(failing.bodies) == 2  # the one retry
    assert "judge failed (http 503); sent the offline top 3, not judged" in g.warnings
    assert g.judged is False and len([e for e in g.entries if e.kind == "ledger"]) == 2
    assert len([e for e in g.entries if e.kind != "ledger"]) == 3
    assert not _record_file(layout).exists()
    assert _log(layout)[0]["judge_outcome"] == "failed: http 503" and _log(layout)[0]["judge_retries"] == 1
    working = _Sender({"cheese": 0.9})
    assert _judged(layout, working).judged is True and len(working.bodies) == 1


def test_an_offline_record_is_not_reused_once_the_judge_is_on(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _design(layout)
    _claims(layout, *FIVE)
    bundle, items, leaf = _load(layout)
    records, log = layout.cache_dir / "guidance" / "records", layout.cache_dir / "guidance" / "log.jsonl"
    ga.assemble_guidance(layout, bundle, items, leaf, phase="plan", records_dir=records, log_path=log)
    sender = _Sender({"cheese": 0.9})
    assert _judged(layout, sender).reused is False and len(sender.bodies) == 1


@pytest.mark.parametrize("phase", ["design", "finish"])
def test_design_and_finish_make_no_judge_call(tmp_path: Path, phase: str) -> None:
    layout = _ws(tmp_path)
    _design(layout)
    _claims(layout, *FIVE)
    sender = _Sender()
    assert _judged(layout, sender, phase).judged is None and sender.bodies == []


def test_no_document_makes_no_judge_call(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _documents(layout)
    _claims(layout, *FIVE)
    sender = _Sender()
    assert _judged(layout, sender).judged is None and sender.bodies == []


def test_no_candidates_makes_no_judge_call(tmp_path: Path) -> None:
    layout = _ws(tmp_path)
    _design(layout)
    sender = _Sender()
    g = _judged(layout, sender)
    assert sender.bodies == [] and g.judged is False and g.entries == ()
