"""Workspace mutations as `MutationSpec`s: parameters, core call,
projection, and any outcome fact the projection's keys do not carry (see
`gw_wire.outcome`). Each parameter means what its `gw` flag means; see
`mutations.py` for the plan/apply contract itself."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from types import MappingProxyType
from typing import Any

from gw_kernel.workspace.config import load_workspace_config
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_orchestrate.stage_advance import AdvanceRequest, StageAdvance, run_stage_advance
from gw_wiki.proposals import Decision, ProposalDecideRun, run_proposal_decide
from gw_wiki.proposals.commands import human_actor
from gw_wiki.scan import RepoScanRun, run_repo_scan
from gw_wiki.wiki_page import SectionWriteRun, run_section_write
from gw_wire.outcome import classify
from gw_wire.wiki import proposal_decide_payload, repo_scan_payload, section_write_payload
from gw_wire.work import advance_payload, archive_payload, decision_payload
from gw_work.archive.commands import ArchiveRun, run_archive
from gw_work.commands import DecisionCommandResult, run_decision_answer

from gw_serve.mutations import BeforeApply, MutationSpec, Params
from gw_serve.params import Param, ParamError, ParamType


def _body(name: str, type_: ParamType, *, required: bool = False, default: object = None) -> Param:
    return Param(name, type_, required=required, default=default, location="body")


def _opt(params: Params, key: str) -> str | None:
    value = params[key]
    return str(value) if value else None


def _run_advance(
    layout: WorkspaceLayout, params: Params, as_of: datetime, dry_run: bool, before_apply: BeforeApply | None = None
) -> StageAdvance:
    released = _opt(params, "released_at")
    request = AdvanceRequest(
        str(params["path"]),
        as_of.date(),
        effort=_opt(params, "effort"),
        owner=_opt(params, "owner"),
        resolved_in=_opt(params, "resolved_in"),
        released_at=None if released is None else date.fromisoformat(released),
        return_=bool(params["return"]),
        dry_run=dry_run,
    )
    return run_stage_advance(layout, request, before_apply=before_apply)


def _project_advance(result: object, params: Params, _dry_run: bool) -> dict[str, Any]:
    assert isinstance(result, StageAdvance)
    return advance_payload(result, str(params["path"]))


ADVANCE = MutationSpec(
    route="/v1/work/advance",
    command="work advance",
    summary="Advance a work item to its next pipeline stage",
    params=(
        _body("path", "str", required=True),
        _body("effort", "str"),
        _body("owner", "str"),
        _body("resolved_in", "str"),
        _body("released_at", "date"),
        _body("return", "bool", default=False),
    ),
    run=_run_advance,
    project=_project_advance,
)


def _paths(params: Params) -> list[str] | None:
    value = params["paths"]
    return None if value is None else [str(path) for path in value]


def _validate_archive(params: Params) -> None:
    if params["paths"] == []:
        raise ParamError("`paths` must be non-empty; omit it (or send null) to sweep every eligible item")


def _run_archive(
    layout: WorkspaceLayout, params: Params, as_of: datetime, dry_run: bool, before_apply: BeforeApply | None = None
) -> ArchiveRun:
    # `()` keeps the wiki lane out entirely: phase 0 exposes `gw work archive`, not `gw archive`.
    return run_archive(layout, _paths(params), (), today=as_of.date(), dry_run=dry_run, before_apply=before_apply)


def _project_archive(result: object, _params: Params, dry_run: bool) -> dict[str, Any]:
    assert isinstance(result, ArchiveRun)
    return archive_payload(result, dry_run=dry_run)


ARCHIVE = MutationSpec(
    route="/v1/work/archive",
    command="work archive",
    summary="Archive terminal work items (named, or a sweep)",
    params=(_body("paths", "list[str]"),),
    run=_run_archive,
    project=_project_archive,
    # A named path the sweep did not map is `incomplete`.
    # Relies on `wiki_slugs=()`: `ok` is not read, so a wiki-lane refusal would classify as success.
    outcome=lambda payload, params: classify(payload, targets=_paths(params) or []),
    validate=_validate_archive,
    # The CLI maps a ValueError from archive to `io`, not `unresolved` (work_cli/main.py:574).
    errors=((WorkspaceError, "workspace"), ((OSError, ValueError), "io")),
)


_DISPOSITIONS: Mapping[str, Decision] = MappingProxyType(
    {"approve": "approved", "reject": "rejected", "supersede": "superseded"}
)


def _validate_decide(params: Params) -> None:
    decision = params["decision"]
    if decision not in _DISPOSITIONS:
        raise ParamError("`decision` must be `approve`, `reject` or `supersede`")
    if decision == "supersede" and not params["superseded_by"]:
        raise ParamError("`supersede` needs `superseded_by`")
    if decision != "supersede" and params["superseded_by"] is not None:
        raise ParamError("`superseded_by` is only allowed with `supersede`")


def _run_decide(
    layout: WorkspaceLayout, params: Params, as_of: datetime, dry_run: bool, before_apply: BeforeApply | None = None
) -> ProposalDecideRun:
    # `by` is left to core: the same `human:<handle>` from git the CLI records. Stamp the reviewed
    # instant, including during apply.
    return run_proposal_decide(
        layout,
        str(params["target"]),
        _DISPOSITIONS[str(params["decision"])],
        at=as_of,
        superseded_by=_opt(params, "superseded_by"),
        note=_opt(params, "note"),
        dry_run=dry_run,
        before_apply=before_apply,
    )


def _project_decide(result: object, _params: Params, _dry_run: bool) -> dict[str, Any]:
    assert isinstance(result, ProposalDecideRun)
    return proposal_decide_payload(result)


DECIDE = MutationSpec(
    route="/v1/wiki/proposal/decide",
    command="wiki proposal decide",
    summary="Approve, reject or supersede a wiki proposal",
    params=(
        _body("target", "str", required=True),
        _body("decision", "str", required=True),
        _body("superseded_by", "str"),
        _body("note", "str"),
    ),
    run=_run_decide,
    project=_project_decide,
    validate=_validate_decide,
)


def _run_decision_answer(
    layout: WorkspaceLayout, params: Params, as_of: datetime, dry_run: bool, before_apply: BeforeApply | None = None
) -> DecisionCommandResult:
    return run_decision_answer(
        layout,
        str(params["path"]),
        str(params["id"]),
        answer=str(params["answer"]),
        rationale=_opt(params, "rationale"),
        on=as_of.date(),
        decided_by=_opt(params, "decided_by") or human_actor(layout.root),
        dry_run=dry_run,
        before_apply=before_apply,
    )


def _project_decision_answer(result: object, _params: Params, _dry_run: bool) -> dict[str, Any]:
    assert isinstance(result, DecisionCommandResult)
    return decision_payload(result)


DECISION_ANSWER = MutationSpec(
    route="/v1/work/decision/answer",
    command="work decision answer",
    summary="Answer an open decision in a work item's ledger",
    params=(
        _body("path", "str", required=True),
        _body("id", "str", required=True),
        _body("answer", "str", required=True),
        _body("rationale", "str"),
        _body("decided_by", "str"),
    ),
    run=_run_decision_answer,
    project=_project_decision_answer,
)


def _run_section(
    layout: WorkspaceLayout, params: Params, as_of: datetime, dry_run: bool, before_apply: BeforeApply | None = None
) -> SectionWriteRun:
    return run_section_write(
        layout,
        str(params["id"]),
        str(params["heading"]),
        str(params["body"]),
        today=as_of.date(),
        dry_run=dry_run,
        before_apply=before_apply,
    )


def _project_section(result: object, _params: Params, _dry_run: bool) -> dict[str, Any]:
    assert isinstance(result, SectionWriteRun)
    return section_write_payload(result)


SECTION_WRITE = MutationSpec(
    route="/v1/wiki/section",
    command="wiki section write",
    summary="Replace one prose-owned ## section of a wiki page",
    params=(
        _body("id", "str", required=True),
        _body("heading", "str", required=True),
        _body("body", "str", required=True),
    ),
    run=_run_section,
    project=_project_section,
)


def _run_scan(
    layout: WorkspaceLayout, params: Params, as_of: datetime, dry_run: bool, before_apply: BeforeApply | None = None
) -> RepoScanRun:
    # Structural only (D-001): serve never narrates, so no model is ever built here.
    return run_repo_scan(
        layout,
        load_workspace_config(layout),
        repo=str(params["repo"]),
        at=as_of,
        today=as_of.date(),
        dry_run=dry_run,
        before_apply=before_apply,
    )


def _project_scan(result: object, _params: Params, _dry_run: bool) -> dict[str, Any]:
    assert isinstance(result, RepoScanRun)
    return repo_scan_payload(result)


SCAN = MutationSpec(
    route="/v1/scan",
    command="scan",
    summary="Structural scan of one repository (no narration)",
    params=(_body("repo", "str", required=True),),
    run=_run_scan,
    project=_project_scan,
    # A plan whose structural pass already reports errors is not applied.
    outcome=lambda payload, _params: classify(payload, refused=bool(payload["errors"]) and not payload["applied"]),
)
