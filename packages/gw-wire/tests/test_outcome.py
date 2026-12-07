"""The one outcome classifier, held to the rules each interface used before it.

A new mutation projection is added to `PROJECTIONS` here, with a sample for
every outcome it can carry.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, get_args

import pytest
from gw_wire.errors import REASONS
from gw_wire.outcome import Outcome, Verdict, classify
from gw_wire.wiki import repo_scan_outcome
from samples_wiki import WIKI
from samples_work import WORK

PROJECTIONS = (
    "work.advance_payload",
    "work.file_payload",
    "work.obligation_payload",
    "work.decision_payload",
    "work.overturn_payload",
    "work.regen_index_payload",
    "work.archive_payload",
    "work.path_mutation_payload",
    "work.touch_active_work_payload",
    "work.gate_run_payload",
    "work.gate_wait_payload",
    "work.gate_check_payload",
    "work.migrate_placement_payload",
    "work.place_payload",
    "work.integrate_payload",
    "work.accept_integration_payload",
    "wiki.proposal_decide_payload",
    "wiki.proposal_file_payload",
    "wiki.section_write_payload",
    "wiki.repo_scan_payload",
)

SERVE = frozenset(
    {
        "work.advance_payload",
        "work.archive_payload",
        "work.decision_payload",
        "wiki.proposal_decide_payload",
        "wiki.section_write_payload",
        "wiki.repo_scan_payload",
    }
)

SAMPLES: dict[str, tuple[str, Callable[[], object]]] = {
    f"{name}[{index}]": (name, thunk) for name in PROJECTIONS for index, thunk in enumerate({**WORK, **WIKI}[name])
}

_REFUSED_PLAN_NEVER_APPLIES = "gw_pipeline/transactions.py:877-879 raises on a refused work mutation before any effect"

# Synthetic samples carrying both a refusal and a rolled-back apply: the old
# serve order answered incomplete-apply, the old CLI order refused. No core
# can produce the state, so only the shared precedence is asserted.
UNREACHABLE_BOTH_SET: dict[str, str] = {
    "work.regen_index_payload[0]": _REFUSED_PLAN_NEVER_APPLIES,
    "work.path_mutation_payload[0]": f"{_REFUSED_PLAN_NEVER_APPLIES}; gw_work/commands.py:1573, :1612",
    "work.path_mutation_payload[4]": f"{_REFUSED_PLAN_NEVER_APPLIES}; gw_work/commands.py:1573, :1612",
}

# Samples only `repo_scan_outcome` refuses: a plan with structural errors is
# not applied, a fact no key `classify` reads carries.
REPO_SCAN_ONLY_REFUSAL = frozenset({"wiki.repo_scan_payload[0]"})


def _applied_incompletely(p: Mapping[str, Any]) -> bool:
    """`gw_serve/mutations.py:77-79`, and the CLI's verbatim copies of it."""
    return bool(p.get("applied")) and bool(p.get("rolled_back") or p.get("failures"))


# The CLI's rules before it called classify, kept for parity only.
def _old_cli(name: str, p: Mapping[str, Any]) -> str | None:
    if p.get("conflict"):
        return "conflict"
    if p.get("refusal") is not None or p.get("refusals"):
        return "refused"
    if name == "work.file_payload":  # work_cli/main.py:239
        return "incomplete-apply" if p["rolled_back"] or p["failures"] else None
    return "incomplete-apply" if _applied_incompletely(p) else None


def _old_serve_refused(name: str, p: Mapping[str, Any], targets: Sequence[str]) -> str | None:
    """The four `refused` callbacks of `gw_serve/mutation_specs.py`."""
    if name == "work.archive_payload":  # :106
        if p["conflict"]:
            return "conflict"
        if p["refusals"] or not p["ok"]:
            return "refused"
        return "incomplete" if any(path not in p["path_mapping"] for path in targets) else None
    if name == "wiki.proposal_decide_payload":  # :169
        return "refused" if p["refusals"] else None
    if name == "wiki.repo_scan_payload":  # :282
        return "refused" if p["refusal"] is not None or p["errors"] else None
    return "refused" if p["refusal"] is not None else None  # :61


def _old_serve(name: str, p: Mapping[str, Any], *, after_apply: bool, targets: Sequence[str] = ()) -> str | None:
    if after_apply and _applied_incompletely(p):
        return "incomplete-apply"
    return _old_serve_refused(name, p, targets)


def _serve_verdict(name: str, p: Mapping[str, Any]) -> str | None:
    if name == "wiki.repo_scan_payload":
        return repo_scan_outcome(p).verdict
    return classify(p).verdict


def _old_rules_disagree(sample: str, name: str, p: Mapping[str, Any]) -> bool:
    cli = _old_cli(name, p)
    if cli in ("conflict", "refused") and _applied_incompletely(p):
        return True
    if sample in REPO_SCAN_ONLY_REFUSAL:
        return False
    return name in SERVE and cli != _old_serve(name, p, after_apply=True)


@pytest.mark.parametrize("sample", SAMPLES)
def test_parity_with_the_old_rules(sample: str) -> None:
    name, thunk = SAMPLES[sample]
    p = thunk()
    assert isinstance(p, dict)
    disagree = _old_rules_disagree(sample, name, p)
    assert disagree == (sample in UNREACHABLE_BOTH_SET), f"{sample}: unlisted or stale old-rule disagreement"
    if disagree:
        assert classify(p).verdict == _old_cli(name, p)
        return
    if name != "work.place_payload":  # its CLI rule reads the typed result, not the payload
        assert classify(p).verdict == _old_cli(name, p)
    if name in SERVE:
        verdict = _serve_verdict(name, p)
        assert verdict == _old_serve(name, p, after_apply=True)
        # Serve asks before apply only of a dry-run plan, which never carries apply facts.
        if not (p["applied"] or p["rolled_back"] or p["failures"]):
            assert verdict == _old_serve(name, p, after_apply=False)


def test_listed_exceptions_name_real_samples() -> None:
    assert set(UNREACHABLE_BOTH_SET) | REPO_SCAN_ONLY_REFUSAL <= set(SAMPLES)


@pytest.mark.parametrize("sample", [key for key in SAMPLES if key.startswith("work.archive_payload")])
@pytest.mark.parametrize("after_apply", [False, True])
def test_archive_targets_parity(sample: str, after_apply: bool) -> None:
    p = SAMPLES[sample][1]()
    assert isinstance(p, dict)
    clean = {**p, "ok": True, "conflict": [], "refusals": [], "rolled_back": False, "failures": []}
    for targets in ([], list(clean["path_mapping"]), [*clean["path_mapping"], "work/missing"]):
        expected = _old_serve("work.archive_payload", clean, after_apply=after_apply, targets=targets)
        assert classify(clean, targets=targets).verdict == expected


@pytest.mark.parametrize(
    ("name", "verdict"),
    [
        (name, verdict)
        for name, verdicts in {
            "work.advance_payload": ("refused", "incomplete-apply"),
            "work.file_payload": ("refused", "incomplete-apply"),
            "work.obligation_payload": ("refused", "incomplete-apply"),
            "work.decision_payload": ("refused", "incomplete-apply"),
            "work.overturn_payload": ("refused", "incomplete-apply"),
            "work.regen_index_payload": ("refused", "incomplete-apply"),
            "work.archive_payload": ("conflict", "refused", "incomplete-apply"),
            "work.path_mutation_payload": ("refused", "incomplete-apply"),
            "work.touch_active_work_payload": ("refused",),
            "work.gate_run_payload": ("refused",),
            "work.gate_wait_payload": ("refused",),
            "work.gate_check_payload": ("refused",),
            "work.migrate_placement_payload": ("refused",),
            "work.place_payload": ("refused",),
            "work.integrate_payload": ("refused",),
            "work.accept_integration_payload": ("refused",),
            "wiki.proposal_decide_payload": ("refused", "incomplete-apply"),
            "wiki.proposal_file_payload": ("refused", "incomplete-apply"),
            "wiki.section_write_payload": ("refused", "incomplete-apply"),
            "wiki.repo_scan_payload": ("refused", "incomplete-apply"),
        }.items()
        for verdict in verdicts
    ],
)
def test_every_outcome_a_projection_can_carry_has_a_reachable_sample(name: str, verdict: str) -> None:
    found = {
        classify(thunk()).verdict  # type: ignore[arg-type]
        for sample, (projection, thunk) in SAMPLES.items()
        if projection == name and sample not in UNREACHABLE_BOTH_SET
    }
    assert verdict in found


# Their CLI sites pass `check()` only a refused message, so no other verdict may be reachable.
REFUSAL_ONLY = (
    "work.gate_run_payload",
    "work.gate_wait_payload",
    "work.gate_check_payload",
    "work.integrate_payload",
    "work.accept_integration_payload",
    "work.touch_active_work_payload",
    "work.migrate_placement_payload",
    "work.place_payload",
)


@pytest.mark.parametrize("sample", [key for key, (name, _) in SAMPLES.items() if name in REFUSAL_ONLY])
def test_refusal_only_projections_carry_no_other_outcome_key(sample: str) -> None:
    p = SAMPLES[sample][1]()
    assert isinstance(p, dict)
    assert not {"conflict", "refusals", "rolled_back", "failures"} & set(p)


def test_empty_payload_is_ok() -> None:
    assert classify({}) == Outcome(None, ())
    assert classify({}).ok
    assert not classify({"refusal": "r"}).ok


@pytest.mark.parametrize("refusal", ["no-repo", {"reason": "r", "detail": "d"}, {"kind": "k", "detail": "d"}])
def test_each_refusal_shape_is_refused(refusal: object) -> None:
    assert classify({"refusal": refusal}).verdict == "refused"


def test_refusals_list_is_refused() -> None:
    assert classify({"refusals": [{"path": "work/a", "kind": "k", "detail": "d"}]}).verdict == "refused"
    assert classify({"refusals": []}).verdict is None


def test_ok_false_alone_is_not_a_verdict() -> None:  # D-015
    assert classify({"ok": False}).verdict is None


def test_rolled_back_or_failures_is_incomplete_apply_without_applied_gate() -> None:
    assert classify({"applied": False, "rolled_back": True}).verdict == "incomplete-apply"
    out = classify({"applied": False, "failures": ["f"]})
    assert out.verdict == "incomplete-apply"
    assert out.failures == ("f",)


def test_incomplete_apply_keyword_overrides_payload_facts() -> None:
    assert classify({"failures": ["f"]}, incomplete_apply=False).verdict is None
    assert classify({}, incomplete_apply=True).verdict == "incomplete-apply"


def test_refused_keyword() -> None:
    assert classify({}, refused=True).verdict == "refused"


def test_missing_target_is_incomplete() -> None:
    assert classify({"path_mapping": {"work/a": "x"}}, targets=["work/a", "work/b"]).verdict == "incomplete"
    assert classify({"path_mapping": {"work/a": "x"}}, targets=["work/a"]).verdict is None
    assert classify({}, targets=["work/a"]).verdict == "incomplete"


def test_precedence() -> None:
    both: dict[str, Any] = {"conflict": ["work/a"], "refusals": [{}], "rolled_back": True, "path_mapping": {}}
    assert classify(both, targets=["work/z"]).verdict == "conflict"
    assert classify({**both, "conflict": []}, targets=["work/z"]).verdict == "refused"
    assert classify({**both, "conflict": [], "refusals": []}, targets=["work/z"]).verdict == "incomplete-apply"
    assert classify({"path_mapping": {}}, targets=["work/z"]).verdict == "incomplete"


def test_proposal_decide_failed_apply_is_incomplete_apply() -> None:
    payload = {"ok": False, "refusals": [], "applied": True, "rolled_back": False, "failures": ["p: k -- e"]}
    assert classify(payload).verdict == "incomplete-apply"


@pytest.mark.parametrize(
    ("sample", "verdict"),
    [
        ("wiki.repo_scan_payload[0]", "refused"),  # a plan with structural errors
        ("wiki.repo_scan_payload[1]", "incomplete-apply"),  # applied, with errors
        ("wiki.repo_scan_payload[2]", "refused"),  # unknown repository
    ],
)
def test_repo_scan_outcome(sample: str, verdict: str) -> None:
    p = SAMPLES[sample][1]()
    assert isinstance(p, dict)
    assert repo_scan_outcome(p).verdict == verdict


@pytest.mark.parametrize("applied", [False, True])
def test_repo_scan_outcome_without_errors_is_ok(applied: bool) -> None:
    p = {"refusal": None, "applied": applied, "rolled_back": False, "failures": [], "errors": []}
    assert repo_scan_outcome(p).ok


def test_every_verdict_is_an_envelope_reason() -> None:
    assert set(get_args(Verdict)) <= set(REASONS)
