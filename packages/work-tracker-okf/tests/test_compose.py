from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
import work_tracker_okf.compose as compose
from okf_ext.shape import load_sections
from okf_ext.tables import read_section
from okf_ext.tags import VOCABULARY_FILENAME, VocabularyError
from okf_io import load, load_bundle, validate
from work_helpers import CONFORMANT_TODAY, make_item, write_item
from work_tracker_okf import IGNORE, load_items
from work_tracker_okf.compose import (
    PLAN_HEADING,
    FilingApplication,
    FilingApplyError,
    advance_and_stamp,
    apply_file_and_reconcile,
    ensure_plan_row,
    plan_file_and_reconcile,
    plan_row_splice,
    stage_artifact_for_source,
    stage_artifact_ref,
    stamp_for,
)
from work_tracker_okf.filing import FilingSeed
from work_tracker_okf.init import install_bundle
from work_tracker_okf.paths import MANAGED_ARTIFACTS, artifact_ref
from work_tracker_okf.pipeline import PACKAGED_DEFINITION, ArtifactSpec, parse_path_rules
from work_tracker_okf.resources import assets_root
from work_tracker_okf.rules import PLAN_TABLE_SPEC
from work_tracker_okf.vocabulary import PLAN_SOURCE_ID, SPEC_SOURCE_ID

TODAY = date(2026, 8, 22)
ITEM = "work/release-r1/children/epic-migration/children/feature-cutover"


def _snapshot_bytes(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    install_bundle(tmp_path, today=TODAY, dry_run=False)
    return tmp_path


@pytest.fixture
def section_set():
    return load_sections(assets_root() / "sections")


def _write_feature(root: Path, *, phase: str = "design", work_status: str = "open") -> Path:
    return write_item(
        root,
        ITEM,
        f"type: Feature\nwork_status: {work_status}\nphase: {phase}\nstatus: draft\n"
        "opened: 2026-08-22\nupdated: 2026-08-22\naffects: [packages/work-tracker-okf]\n",
    )


def test_stamp_for_uses_canonical_managed_names_and_reads_h1(root: Path) -> None:
    target = root / ITEM / "references" / "01-design.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Canonical design\n", encoding="utf-8")
    ref, title = stamp_for(root, make_item(ITEM, title="Cutover"), SPEC_SOURCE_ID, definition=PACKAGED_DEFINITION)
    assert ref == artifact_ref(ITEM, MANAGED_ARTIFACTS["design"])
    assert ref.resource == f"/{ITEM}/references/01-design.md"
    assert title == "Canonical design"


def test_stamp_for_plan_and_fallback_title_are_canonical(tmp_path: Path) -> None:
    item = make_item(ITEM, title="Cutover")
    ref, title = stamp_for(tmp_path, item, PLAN_SOURCE_ID, definition=PACKAGED_DEFINITION)
    assert ref.rel == f"{ITEM}/references/02-plan.md"
    assert title == "Plan — Cutover"


def test_stamp_for_refuses_an_unmanaged_transition_source(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        stamp_for(tmp_path, make_item(ITEM), "legacy-design-spec", definition=PACKAGED_DEFINITION)


def test_stamp_for_titles_a_supplied_body_without_loading(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / ITEM / "references" / "01-design.md"
    target.parent.mkdir(parents=True)
    target.write_text("# On disk\n", encoding="utf-8")
    monkeypatch.setattr(compose, "load", lambda path: pytest.fail(f"loaded {path}"))
    seen = []

    def body_of(ref):
        seen.append(ref)
        return "intro\n\n# Supplied ###\n"

    ref, title = stamp_for(
        tmp_path, make_item(ITEM, title="Cutover"), SPEC_SOURCE_ID, definition=PACKAGED_DEFINITION, body_of=body_of
    )
    assert seen == [ref]
    assert title == "Supplied ###"


def test_stamp_for_supplied_body_without_h1_uses_the_fallback(tmp_path: Path) -> None:
    item = make_item(ITEM, title="Cutover")
    _ref, title = stamp_for(
        tmp_path, item, SPEC_SOURCE_ID, definition=PACKAGED_DEFINITION, body_of=lambda ref: "no heading\n"
    )
    assert title == "Design spec — Cutover"


def test_stamp_for_supplier_none_defers_to_the_file(tmp_path: Path) -> None:
    target = tmp_path / ITEM / "references" / "01-design.md"
    target.parent.mkdir(parents=True)
    target.write_text("---\ntype: Spec\n# yaml comment\n---\n# From file\n", encoding="utf-8")
    _ref, title = stamp_for(
        tmp_path,
        make_item(ITEM, title="Cutover"),
        SPEC_SOURCE_ID,
        definition=PACKAGED_DEFINITION,
        body_of=lambda ref: None,
    )
    assert title == "From file"


def test_stamp_for_supplier_none_and_no_file_is_the_fallback(tmp_path: Path) -> None:
    _ref, title = stamp_for(
        tmp_path,
        make_item(ITEM, title="Cutover"),
        SPEC_SOURCE_ID,
        definition=PACKAGED_DEFINITION,
        body_of=lambda ref: None,
    )
    assert title == "Design spec — Cutover"


def test_plan_row_splice_is_pure_and_uses_root_absolute_resource(tmp_path: Path) -> None:
    page = _write_feature(tmp_path, phase="plan")
    document = load(page)
    ref = artifact_ref(ITEM, MANAGED_ARTIFACTS["plan"])
    before = document.body
    splice = plan_row_splice(document, ref)
    assert splice.changed and document.body == before
    assert f"Execute implementation plan: /{ITEM}/references/02-plan.md" in splice.after


def test_ensure_plan_row_is_idempotent_and_valid(tmp_path: Path) -> None:
    document = load(_write_feature(tmp_path, phase="plan"))
    ref = artifact_ref(ITEM, MANAGED_ARTIFACTS["plan"])
    assert ensure_plan_row(document, ref)
    once = document.body
    assert not ensure_plan_row(document, ref)
    assert document.body == once
    assert read_section(document.body, PLAN_HEADING, PLAN_TABLE_SPEC).state == "ok"


def test_advance_and_stamp_registers_the_canonical_design_source(root: Path) -> None:
    page = _write_feature(root)
    target = root / ITEM / "references" / "01-design.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Design\n", encoding="utf-8")
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE),
        ITEM,
        today=TODAY,
        effort="small",
        dry_run=False,
    )
    assert outcome.written and outcome.stamped is not None
    data = load(page).fm_data()
    assert data["phase"] == "plan"
    assert data["sources"][0]["id"] == "design"
    assert data["sources"][0]["resource"] == f"/{ITEM}/references/01-design.md"


def test_advance_and_stamp_defaults_to_a_write_free_dry_run(root: Path) -> None:
    page = _write_feature(root)
    before = page.read_bytes()
    outcome = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="small")
    assert not outcome.written
    assert page.read_bytes() == before


def test_advance_and_stamp_routes_design_completion_by_the_given_definition(root: Path) -> None:
    page = _write_feature(root)
    target = root / ITEM / "references" / "01-design.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Design\n", encoding="utf-8", newline="")
    skip_plan = replace(
        PACKAGED_DEFINITION,
        path_rules=PACKAGED_DEFINITION.path_rules
        + parse_path_rules([{"match": {"type": "Feature"}, "stages": ["design", "execute", "finish"]}], source="test"),
    )
    before = _snapshot_bytes(root)
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium", dry_run=True, definition=skip_plan
    )
    assert outcome.plan.refusal is None
    assert next(change.after for change in outcome.plan.changes if change.key == "phase") == "execute"
    assert outcome.stamped is not None and outcome.stamped.resource == f"/{ITEM}/references/01-design.md"
    assert not outcome.written
    assert page.read_bytes() == before[page.relative_to(root).as_posix()]
    assert _snapshot_bytes(root) == before


def test_plan_complete_stamps_plan_and_syncs_the_row(root: Path) -> None:
    page = _write_feature(root, phase="plan")
    target = root / ITEM / "references" / "02-plan.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Plan\n", encoding="utf-8")
    outcome = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, dry_run=False)
    data = load(page).fm_data()
    assert outcome.plan_row
    assert data["work_status"] == "accepted"
    assert data["sources"][0]["resource"] == f"/{ITEM}/references/02-plan.md"
    assert f"Execute implementation plan: /{ITEM}/references/02-plan.md" in load(page).body


@pytest.mark.parametrize("phase, filename", [("design", "01-design.md"), ("plan", "02-plan.md")])
@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
def test_completion_requires_a_regular_artifact(
    root: Path, phase: str, filename: str, directory: bool, dry_run: bool
) -> None:
    _write_feature(root, phase=phase)
    target = root / ITEM / "references" / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    if directory:
        target.mkdir()
    before = _snapshot_bytes(root)
    outcome = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium", dry_run=dry_run)
    assert outcome.plan.refusal == "artifact-missing"
    assert not outcome.plan.stamp_baseline
    assert str(target) in outcome.plan.detail
    assert outcome.plan.changes == ()
    assert outcome.plan.stamp_source is None and not outcome.plan.sync_plan_table
    assert outcome.plan.trigger is None
    assert outcome.stamped is None and outcome.stamp_title is None
    assert not outcome.plan_row and not outcome.written
    assert _snapshot_bytes(root) == before


def test_stale_source_does_not_satisfy_canonical_artifact(root: Path) -> None:
    page = _write_feature(root)
    page.write_text(
        page.read_text(encoding="utf-8").replace(
            "affects:", f"sources:\n  - id: design\n    resource: /{ITEM}/references/old-design.md\naffects:"
        ),
        encoding="utf-8",
    )
    outcome = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium")
    assert outcome.plan.refusal == "artifact-missing"
    assert not outcome.plan.stamp_baseline


@pytest.mark.parametrize("source", [None, "old-design.md"])
def test_canonical_artifact_succeeds_without_current_source(root: Path, source: str | None) -> None:
    page = _write_feature(root)
    if source:
        page.write_text(
            page.read_text(encoding="utf-8").replace(
                "affects:", f"sources:\n  - id: design\n    resource: /{ITEM}/references/{source}\naffects:"
            ),
            encoding="utf-8",
        )
    target = root / ITEM / "references" / "01-design.md"
    target.parent.mkdir(parents=True)
    target.write_text("Plain text without frontmatter\n", encoding="utf-8")
    outcome = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium", dry_run=False)
    assert outcome.plan.refusal is None and outcome.written
    assert outcome.stamped is not None and outcome.stamped.resource == f"/{ITEM}/references/01-design.md"


def test_missing_artifact_does_not_override_phase_mismatch(root: Path) -> None:
    _write_feature(root)
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, expected_phase="plan", effort="medium"
    )
    assert outcome.plan.refusal == "phase-mismatch"


def test_dispatch_and_finish_return_do_not_require_artifacts(root: Path) -> None:
    _write_feature(root, phase="finish", work_status="in-progress")
    returned = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, return_=True)
    assert returned.plan.refusal is None and returned.plan.stamp_source is None
    page = _write_feature(root)
    page.write_text(page.read_text(encoding="utf-8").replace("phase: design\n", ""), encoding="utf-8")
    dispatched = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY)
    assert dispatched.plan.refusal is None and dispatched.plan.stamp_source is None
    assert page.exists()


def test_artifact_stat_permission_error_propagates(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_feature(root)
    target = root / ITEM / "references" / "01-design.md"
    original_stat = Path.stat

    def denied(path: Path, *args, **kwargs):
        if path == target:
            raise PermissionError("denied")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    with pytest.raises(PermissionError, match="denied"):
        advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium")


def test_artifact_symlink_uses_resolved_file_type(root: Path) -> None:
    _write_feature(root)
    target = root / ITEM / "references" / "01-design.md"
    target.parent.mkdir(parents=True)
    target.symlink_to("missing.md")
    missing = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium")
    assert missing.plan.refusal == "artifact-missing"
    (target.parent / "missing.md").write_text("# Design\n", encoding="utf-8")
    present = advance_and_stamp(load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium")
    assert present.plan.refusal is None


def test_composed_filing_preflights_page_and_log_without_writing(root: Path, section_set) -> None:
    bundle = load_bundle(root, ignore=IGNORE)
    seed = FilingSeed(type="Epic", title="Migration", description="d", on=TODAY)
    outcome = plan_file_and_reconcile(bundle, load_items(bundle), seed, section_set)
    assert outcome.plan.refusal is None
    assert outcome.plan.filing.path == "work/epic-migration"
    assert not hasattr(outcome.plan, "indexes")
    assert outcome.plan.log is not None and outcome.plan.log.changed
    assert outcome.application == FilingApplication()
    assert not outcome.plan.filing.target.exists()


def test_filing_plans_no_lane_index(root: Path, section_set) -> None:
    parent_index = root / "work" / "epic-parent" / "children" / "index.md"
    parent_index.parent.mkdir(parents=True)
    parent_index.write_text("human-owned bytes\n", encoding="utf-8")
    write_item(root, "work/epic-parent", "type: Epic\nwork_status: open\nphase: design\ntags: []\n")
    lane_index = root / "work" / "index.md"
    lane_before = lane_index.read_bytes() if lane_index.exists() else None
    bundle = load_bundle(root, ignore=IGNORE)
    outcome = plan_file_and_reconcile(
        bundle,
        load_items(bundle),
        FilingSeed(type="Bug", title="Narrow", description="d", on=TODAY, parent_path="work/epic-parent"),
        section_set,
    )
    assert outcome.plan.refusal is None
    assert not hasattr(outcome.plan, "indexes")
    application = apply_file_and_reconcile(outcome.plan)
    assert not hasattr(application, "indexes")
    assert parent_index.read_bytes() == b"human-owned bytes\n"
    assert (lane_index.read_bytes() if lane_index.exists() else None) == lane_before


def test_filing_a_parent_type_creates_empty_child_index(root: Path, section_set) -> None:
    bundle = load_bundle(root, ignore=IGNORE)
    outcome = plan_file_and_reconcile(
        bundle,
        load_items(bundle),
        FilingSeed(type="Epic", title="Migration", description="d", on=TODAY),
        section_set,
    )
    apply_file_and_reconcile(outcome.plan)
    assert (root / "work" / "epic-migration" / "children" / "index.md").is_file()


def test_composed_filing_applies_page_required_indexes_and_log(root: Path, section_set) -> None:
    bundle = load_bundle(root, ignore=IGNORE)
    seed = FilingSeed(type="Epic", title="Migration", description="d", on=TODAY)
    outcome = plan_file_and_reconcile(bundle, load_items(bundle), seed, section_set)
    application = apply_file_and_reconcile(outcome.plan)
    assert application.written and application.page == outcome.plan.filing.target
    assert (root / "work" / "epic-migration" / "children" / "index.md").is_file()
    assert "filed work/epic-migration (Epic)" in (root / "log.md").read_text(encoding="utf-8")


def test_composed_filing_rechecks_an_owned_directory_collision(root: Path, section_set) -> None:
    bundle = load_bundle(root, ignore=IGNORE)
    outcome = plan_file_and_reconcile(
        bundle,
        load_items(bundle),
        FilingSeed(type="Feature", title="Collision", description="d", on=TODAY),
        section_set,
    )
    outcome.plan.filing.owned_directory.mkdir(parents=True)
    with pytest.raises(FilingApplyError):
        apply_file_and_reconcile(outcome.plan)


def test_refused_filing_is_byte_for_byte_write_free(root: Path, section_set) -> None:
    seed = FilingSeed(type="Feature", title="Twice", description="d", on=TODAY)
    first_bundle = load_bundle(root, ignore=IGNORE)
    first = plan_file_and_reconcile(first_bundle, load_items(first_bundle), seed, section_set)
    assert apply_file_and_reconcile(first.plan).written
    before = _snapshot_bytes(root)

    second_bundle = load_bundle(root, ignore=IGNORE)
    second = plan_file_and_reconcile(second_bundle, load_items(second_bundle), seed, section_set)

    assert second.plan.refusal == "page-exists"
    assert apply_file_and_reconcile(second.plan) == FilingApplication()
    assert _snapshot_bytes(root) == before


def test_stale_log_preserves_concurrent_bytes_and_reports_partial_application(root: Path, section_set) -> None:
    bundle = load_bundle(root, ignore=IGNORE)
    outcome = plan_file_and_reconcile(
        bundle,
        load_items(bundle),
        FilingSeed(type="Feature", title="Stale log", description="d", on=TODAY),
        section_set,
    )
    assert outcome.plan.log is not None
    log_path = root / "log.md"
    concurrent = outcome.plan.log.before.encode("utf-8") + b"\nconcurrent append\n"
    log_path.write_bytes(concurrent)

    with pytest.raises(FilingApplyError) as raised:
        apply_file_and_reconcile(outcome.plan)

    assert isinstance(raised.value, compose.FilingPlanStaleError)
    assert raised.value.application.page == outcome.plan.filing.target
    assert raised.value.application.log is None
    assert not raised.value.application.written
    assert raised.value.expected == outcome.plan.log.before.encode("utf-8")
    assert raised.value.actual == concurrent
    assert log_path.read_bytes() == concurrent


def test_rule_set_matches_the_conformant_vault_gate(conformant_root: Path) -> None:
    bundle = load_bundle(conformant_root, ignore=IGNORE)
    report = validate(bundle, today=CONFORMANT_TODAY, extra_rules=compose.rule_set(conformant_root))
    assert [f"{finding.code} {finding.path}: {finding.message}" for finding in report.errors] == []


def test_rule_set_with_repo_root_adds_both_path_rules(conformant_root: Path) -> None:
    assert (
        len(compose.rule_set(conformant_root, repo_root=conformant_root)) == len(compose.rule_set(conformant_root)) + 2
    )


def test_rule_set_with_repo_roots_adds_both_path_rules(conformant_root: Path) -> None:
    assert (
        len(compose.rule_set(conformant_root, repo_roots=(conformant_root, conformant_root / "work")))
        == len(compose.rule_set(conformant_root)) + 2
    )


def test_rule_set_reports_a_tag_outside_the_vocabulary(root: Path) -> None:
    (root / VOCABULARY_FILENAME).write_text(
        "version: 1\ntags:\n  - name: graph-works\n",
        encoding="utf-8",
    )
    write_item(
        root,
        ITEM,
        "type: Feature\nwork_status: open\nstatus: draft\n"
        "opened: 2026-08-22\nupdated: 2026-08-22\naffects: [packages/work-tracker-okf]\n"
        "tags: [not-in-vocabulary]\n",
    )
    bundle = load_bundle(root, ignore=IGNORE)
    report = validate(bundle, today=TODAY, extra_rules=compose.rule_set(root))
    assert [f.code for f in report.errors if f.code == "tags.unknown"]


def test_rule_set_skips_the_vocabulary_rule_when_tags_yaml_is_absent(root: Path) -> None:
    (root / VOCABULARY_FILENAME).write_text(
        "version: 1\ntags:\n  - name: graph-works\n",
        encoding="utf-8",
    )
    with_vocab = compose.rule_set(root)
    (root / VOCABULARY_FILENAME).unlink()
    without_vocab = compose.rule_set(root)
    assert len(without_vocab) == len(with_vocab) - 1


def test_rule_set_propagates_a_malformed_vocabulary_as_value_error(root: Path) -> None:
    (root / VOCABULARY_FILENAME).write_text("version: 2\n", encoding="utf-8")
    with pytest.raises(VocabularyError):
        compose.rule_set(root)


def test_the_tag_vocabulary_composes_at_error(root: Path) -> None:
    (root / VOCABULARY_FILENAME).write_text(
        "version: 1\ntags:\n  - name: graph-works\n",
        encoding="utf-8",
    )
    write_item(
        root,
        ITEM,
        "type: Feature\nwork_status: open\nstatus: draft\n"
        "opened: 2026-08-22\nupdated: 2026-08-22\naffects: [packages/work-tracker-okf]\n"
        "tags: [not-in-vocabulary]\n",
    )
    bundle = load_bundle(root, ignore=IGNORE)
    report = validate(bundle, today=TODAY, extra_rules=compose.rule_set(root))
    assert {f.severity for f in report.by_code("tags.unknown")} == {"error"}
    assert not report.ok


def test_rule_set_vocabulary_findings_are_always_error(root: Path) -> None:
    (root / VOCABULARY_FILENAME).write_text(
        "version: 1\ntags:\n  - name: graph-works\n",
        encoding="utf-8",
    )
    write_item(
        root,
        ITEM,
        "type: Feature\nwork_status: open\nstatus: draft\n"
        "opened: 2026-08-22\nupdated: 2026-08-22\naffects: [packages/work-tracker-okf]\n"
        "tags: [not-in-vocabulary]\n",
    )
    bundle = load_bundle(root, ignore=IGNORE)
    report = validate(bundle, today=TODAY, extra_rules=compose.rule_set(root))
    tag_findings = [f for f in (*report.errors, *report.warnings) if f.code.startswith("tags.")]
    assert tag_findings
    assert all(f.severity == "error" for f in tag_findings)


def test_plan_reconcile_passes_staleness_and_keeps_the_baseline_request(root: Path) -> None:
    _write_feature(root, phase="plan")
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, expected_phase="plan", stale_spec=("x",)
    )
    assert outcome.plan.refusal is None
    assert outcome.plan.stamp_baseline is True
    assert outcome.plan.transition.phase == "plan"
    assert outcome.stamped is None
    assert not outcome.written


def _renamed(**files: str | tuple[str, bool]):
    artifacts = dict(PACKAGED_DEFINITION.artifacts)
    for stage, value in files.items():
        file, required = value if isinstance(value, tuple) else (value, artifacts[stage].required)
        artifacts[stage] = ArtifactSpec(stage, file, artifacts[stage].source, required)
    return replace(PACKAGED_DEFINITION, artifacts=artifacts)


def test_stage_artifact_ref_accepts_a_name_without_an_ordinal() -> None:
    ref = stage_artifact_ref("work/feature-x", ArtifactSpec("design", "spec.md", "design"))
    assert (ref.rel, ref.source_id) == ("work/feature-x/references/spec.md", "design")


def test_stage_artifact_for_source_finds_every_configured_stage_and_nothing_else() -> None:
    assert stage_artifact_for_source(PACKAGED_DEFINITION, "design").file == "01-design.md"
    assert stage_artifact_for_source(PACKAGED_DEFINITION, "plan").file == "02-plan.md"
    assert stage_artifact_for_source(PACKAGED_DEFINITION, "execute-coverage").stage == "execute"
    with pytest.raises(KeyError):
        stage_artifact_for_source(PACKAGED_DEFINITION, "decisions")


@pytest.mark.parametrize(
    "source, definition, filename, title",
    [
        ("design", _renamed(design="spec.md"), "spec.md", "Design spec — Cutover"),
        ("execute-coverage", PACKAGED_DEFINITION, "03-execute-coverage.md", "Execute coverage — Cutover"),
    ],
)
def test_stamp_for_uses_the_definition_file(tmp_path, source, definition, filename, title) -> None:
    ref, stamp_title = stamp_for(tmp_path, make_item(ITEM, title="Cutover"), source, definition=definition)
    assert ref.rel == f"{ITEM}/references/{filename}"
    assert stamp_title == title
    with pytest.raises(KeyError):
        stamp_for(tmp_path, make_item(ITEM), "decisions", definition=definition)


def test_renamed_design_refuses_when_absent_and_stamps_when_present(root: Path) -> None:
    definition = _renamed(design="spec.md")
    page = _write_feature(root)
    before = _snapshot_bytes(root)
    refused = advance_and_stamp(
        load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium", dry_run=False, definition=definition
    )
    assert refused.plan.refusal == "artifact-missing"
    assert refused.plan.detail.endswith("references/spec.md")
    assert _snapshot_bytes(root) == before
    target = root / ITEM / "references/spec.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Renamed design\n", encoding="utf-8", newline="")
    stamped = advance_and_stamp(
        load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, effort="medium", dry_run=False, definition=definition
    )
    assert stamped.plan.refusal is None and stamped.written
    assert stamped.stamped is not None and stamped.stamped.rel.endswith("references/spec.md")
    assert stamped.stamped.source_id == "design"
    assert stamped.stamp_title == "Renamed design"
    source = load(page).fm_data()["sources"][0]
    assert (source["id"], source["resource"]) == ("design", f"/{ITEM}/references/spec.md")


def test_plan_not_required_completes_without_its_file(root: Path) -> None:
    _write_feature(root, phase="plan")
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE),
        ITEM,
        today=TODAY,
        dry_run=False,
        definition=_renamed(plan=("02-plan.md", False)),
    )
    assert outcome.plan.refusal is None and outcome.written


@pytest.mark.parametrize("directory", [False, True])
def test_required_execute_artifact_refuses_completion_without_the_file(root: Path, directory: bool) -> None:
    _write_feature(root, phase="execute", work_status="in-progress")
    target = root / ITEM / "references/coverage.md"
    if directory:
        target.mkdir(parents=True)
    before = _snapshot_bytes(root)
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE),
        ITEM,
        today=TODAY,
        owner="pat",
        dry_run=False,
        definition=_renamed(execute=("coverage.md", True)),
    )
    assert outcome.plan.refusal == "artifact-missing"
    assert outcome.plan.detail.endswith("references/coverage.md")
    assert outcome.written is False
    assert outcome.plan.changes == () and outcome.plan.trigger is None
    assert _snapshot_bytes(root) == before


def test_required_execute_artifact_allows_completion_with_the_file(root: Path) -> None:
    page = _write_feature(root, phase="execute", work_status="in-progress")
    target = root / ITEM / "references/coverage.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Coverage\n", encoding="utf-8", newline="")
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE),
        ITEM,
        today=TODAY,
        owner="pat",
        dry_run=False,
        definition=_renamed(execute=("coverage.md", True)),
    )
    assert outcome.plan.refusal is None and outcome.written
    assert load(page).fm_data()["phase"] == "finish"


def test_packaged_execute_never_refuses_for_coverage(root: Path) -> None:
    _write_feature(root, phase="execute", work_status="in-progress")
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE), ITEM, today=TODAY, owner="pat", definition=PACKAGED_DEFINITION
    )
    assert outcome.plan.refusal is None


@pytest.mark.parametrize("present", [False, True])
def test_optional_plan_registers_only_an_existing_file(root: Path, present: bool) -> None:
    page = _write_feature(root, phase="plan")
    target = root / ITEM / "references" / "plan.md"
    if present:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# Plan\n", encoding="utf-8", newline="")
    outcome = advance_and_stamp(
        load_bundle(root, ignore=IGNORE),
        ITEM,
        today=TODAY,
        dry_run=False,
        definition=_renamed(plan=("plan.md", False)),
    )
    assert outcome.written
    assert bool(outcome.stamped) is present
    assert outcome.plan_row is present
    assert any(source.id == "plan" for source in load(page).fm.sources) is present


def test_advance_and_stamp_threads_landed_code(root: Path) -> None:
    epic = "work/epic-workspace"
    write_item(root, epic, 'type: Epic\nwork_status: in-progress\nphase: finish\naffects: ["gw:workspace"]\n')
    write_item(root, f"{epic}/children/bug-done", "type: Bug\nwork_status: resolved\nphase: done\n")

    outcome = advance_and_stamp(load_bundle(root, ignore=IGNORE), epic, today=TODAY, landed_code=True)
    assert outcome.plan.refusal == "resolved-in-required"
    assert not outcome.written
