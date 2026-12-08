"""Plain-data projections for wiki results.

Bootstrap, scan, ingest, query, lint, drift, stats, proposal decide/file, section write, tags, claims.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from doc_wiki_okf.ingest import DocumentBrief
from gw_kernel.guidance.claims import ClaimRow, ClaimsRefresh
from gw_kernel.guidance.commands import ClaimsClosureRun, ClaimsShow
from gw_kernel.wiki_stats.commands import HubEntry, WikiStats
from gw_kernel.workspace.init import WorkspaceInit, WorkspacePlan
from gw_wiki.ingest.commands import IngestResult
from gw_wiki.lint_drift.lint import LintReport
from gw_wiki.lint_drift.propagate_drift import DriftBrief, PropagateResult
from gw_wiki.proposals import (
    ProposalChecks,
    ProposalDecideRun,
    ProposalFileRun,
    ProposalListing,
    ProposalPreview,
    ProposalRefusal,
)
from gw_wiki.query.commands import QueryBrief, QueryResult
from gw_wiki.scan.commands import ScanResult, StructuralSummary
from gw_wiki.scan.repo_scan import RepoScanRun
from gw_wiki.scan.scan_contract import ApplyResult
from gw_wiki.wiki_page.citations import Citation, WikiCitations
from gw_wiki.wiki_page.commands import PageLink, PageRead, TreeNode, WikiTree
from gw_wiki.wiki_page.section import SectionWriteRun
from okf_ext.proposals import ApplyResult as ProposalApplyResult
from okf_ext.proposals import Proposal, Refusal, Write
from okf_ext.tags import TagInventory

from gw_wire._jsonable import commit_payload, jsonable
from gw_wire.outcome import Outcome, classify


def _page_link(link: PageLink) -> dict[str, object]:
    return {
        "source": link.source,
        "raw": link.raw,
        "target": link.target,
        "external": link.external,
        "line": link.line,
    }


def page_payload(result: PageRead) -> dict[str, object]:
    """`/v1/wiki/page`: one page with its computed link neighbourhood."""
    return {
        "id": result.id,
        "frontmatter": jsonable(dict(result.frontmatter)),
        "body": result.body,
        "outlinks": [_page_link(link) for link in result.outlinks],
        "backlinks": list(result.backlinks),
        "broken": [_page_link(link) for link in result.broken],
        "parse_error": result.parse_error,
        "refusal": result.refusal,
    }


def _citation(citation: Citation) -> dict[str, object]:
    return {
        "raw": citation.raw,
        "line": citation.line,
        "repo": citation.repo,
        "path": citation.path,
        "start": citation.start,
        "end": citation.end,
        "status": citation.status,
        "candidates": [{"repo": c.repo, "path": c.path} for c in citation.candidates],
    }


def citations_payload(result: WikiCitations) -> dict[str, object]:
    """`/v1/wiki/citations`: a page's code citations, body order, body-relative lines."""
    return {
        "id": result.id,
        "citations": [_citation(citation) for citation in result.citations],
        "refusal": result.refusal,
    }


def bootstrap_payload(result: WorkspaceInit) -> dict[str, object]:
    """Render workspace initialization without exposing installer internals.

    `written` and `deleted` are both read off `diff()`'s line vocabulary
    (`+ ` and `- `), so the JSON can never disagree with the text rendering.
    """
    lines = result.diff().splitlines()
    written = list(dict.fromkeys(line[2:] for line in lines if line.startswith("+ ")))
    deleted = list(dict.fromkeys(line[2:] for line in lines if line.startswith("- ")))
    return {
        "ok": result.ok,
        "changed": result.changed,
        "workspace": str(result.layout.root),
        "bundle_dir": str(result.layout.bundle_dir),
        "config_dir": str(result.layout.config_dir),
        "cache_dir": str(result.layout.cache_dir),
        "created": [str(path) for path in result.created],
        "written": written,
        "deleted": deleted,
    }


def bootstrap_plan_payload(plan: WorkspacePlan) -> dict[str, object]:
    """Render a previewed workspace initialization, keyed like `bootstrap_payload`.

    A sibling rather than a branch inside that function: it takes a
    `WorkspaceInit`, and a plan is a different type with a different vocabulary
    (`is_empty` rather than `changed`). Keeping the key names aligned is what lets
    one caller read either shape — `created` / `written` become `planned`, because
    a plan has created and written nothing.

    `planned` is not shaped like `written`. `written` is a deduped list of bare
    filenames; `planned` is `plan.diff()` split into lines, so it keeps the `+ `,
    `= ` and `! ` markers, is not deduped, and mixes additions, skips and refusals
    in one list. That is deliberate: it makes `--dry-run --json`'s `planned` agree
    line for line with what `--dry-run` prints, and a preview that disagreed with
    its own text rendering would be worse than one that does not match `written`.
    """
    return {
        "ok": plan.ok,
        "changed": not plan.is_empty,
        "workspace": str(plan.layout.root),
        "bundle_dir": str(plan.layout.bundle_dir),
        "config_dir": str(plan.layout.config_dir),
        "cache_dir": str(plan.layout.cache_dir),
        "planned": plan.diff().splitlines(),
    }


def _mirror_keys(structural: StructuralSummary) -> dict[str, object]:
    """The mirror lane's additive block, shared by both scan payloads.

    One function rather than two literal dicts: `scan_normal_payload` and
    `scan_emit_payload` describe the same structural pass, and a key added to
    one and forgotten in the other is the reporting gap D3 closes.
    """
    mirror = structural.mirror
    return {
        "mirror_created": mirror.created,
        "mirror_updated": mirror.regenerated,
        "mirror_moved": mirror.moved,
        "mirror_deleted": mirror.deleted,
        "mirror_declined": mirror.declined,
        "mirror_stranded": mirror.stranded,
        "mirror_skipped_repos": list(mirror.skipped_repos),
        "mirror_errors": [f"{repo}: {error}" for repo, error in mirror.failed_repos],
    }


def scan_normal_payload(result: ScanResult, *, work_indexes: dict[str, Any] | None = None) -> dict[str, object]:
    """Render a local, complete scan result.

    `work_indexes` is the work-lane index reconciliation a successful full scan
    ran (`work.regen_index_payload`); `None` when the scan did not reconcile.
    """
    return {
        "ok": result.ok,
        "short_head": result.worklist.short_head,
        "entities_written": list(result.structural.entities.written),
        "entities_created": list(result.structural.entities.created),
        "entities_updated": list(result.structural.entities.updated),
        "entities_deleted": list(result.structural.entities.deleted),
        "entities_moved": [list(pair) for pair in result.structural.entities.moved],
        "narrated": result.applied.narrated,
        "sections_filled": result.applied.sections_filled,
        "stamped": result.applied.stamped,
        "entity_errors": list(result.errors),
        "warnings": list(result.structural.warnings),
        **_mirror_keys(result.structural),
        "work_indexes": work_indexes,
    }


def scan_emit_payload(
    *,
    worklist_path: Path,
    briefs_dir: Path,
    results_dir: Path,
    short_head: str,
    structural: StructuralSummary,
    work_indexes: dict[str, Any] | None = None,
) -> dict[str, object]:
    """Render the artifact locations produced by an emitted scan."""
    return {
        "worklist_path": str(worklist_path),
        "briefs_dir": str(briefs_dir),
        "results_dir": str(results_dir),
        "short_head": short_head,
        "entities_written": list(structural.entities.written),
        "entities_created": list(structural.entities.created),
        "entities_updated": list(structural.entities.updated),
        "entities_deleted": list(structural.entities.deleted),
        "entities_moved": [list(pair) for pair in structural.entities.moved],
        "entity_errors": list(structural.errors),
        "warnings": list(structural.warnings),
        **_mirror_keys(structural),
        "work_indexes": work_indexes,
    }


def repo_scan_payload(run: RepoScanRun) -> dict[str, object]:
    """`gw scan --repo --no-narrate --json`, and serve's `/v1/scan`: one repository's structural scan.

    `errors` is every structural failure the plan or apply reported; `failures`
    repeats them only once applied, which is what makes an apply incomplete.
    """
    errors = list(run.structural.errors)
    return {
        "repo": run.repo,
        "refusal": run.refusal,
        "detail": run.detail,
        "applied": run.applied,
        "rolled_back": False,
        "failures": errors if run.applied else [],
        "errors": errors,
        "entities_created": list(run.structural.entities.created),
        "entities_updated": list(run.structural.entities.updated),
        "entities_deleted": list(run.structural.entities.deleted),
        "entities_moved": [list(pair) for pair in run.structural.entities.moved],
        "warnings": list(run.structural.warnings),
        **_mirror_keys(run.structural),
        "commit": commit_payload(run.commit),
    }


def repo_scan_outcome(payload: Mapping[str, Any]) -> Outcome:
    """The verdict on `repo_scan_payload`, for the CLI and serve alike.

    A plan whose structural pass already reports errors is not applied, so it
    is refused: no key `classify` reads carries that fact.
    """
    return classify(payload, refused=bool(payload["errors"]) and not payload["applied"])


def scan_apply_payload(result: ApplyResult) -> dict[str, object]:
    """Render durable scan application counts, excluding ``dry_run``."""
    return {
        "narrated": result.narrated,
        "sections_filled": result.sections_filled,
        "stamped": result.stamped,
        "entity_errors": list(result.entity_errors),
    }


def ingest_brief_payload(brief: DocumentBrief) -> dict[str, object]:
    """Render a computed ingest brief. Nothing was written for this payload."""
    return brief.as_data()


def ingest_payload(result: IngestResult) -> dict[str, object]:
    """Render ingest output while keeping suggestion execution state private."""
    warnings: list[str] = []
    if not result.frontmatter_parsed:
        warnings.append("ingestor response frontmatter was not parsed; fallback values were used")
    suggestion_error = result.proposal_status.get("error")
    if suggestion_error:
        warnings.append(f"suggestion phase degraded: {suggestion_error}")
    warnings.extend(f"suggestion apply failed: {entry}" for entry in (result.proposal_status.get("failed") or ()))
    warnings.extend(f"suggestion apply errored: {entry}" for entry in (result.proposal_status.get("errored") or ()))
    warnings.extend(f"proposal type refused: {entry}" for entry in (result.proposal_status.get("pool_refused") or ()))
    if result.proposal_status.get("pool") == "empty":
        warnings.append("no eligible proposal types; suggestion phase skipped")
    warnings.extend(result.notes)
    proposals = [
        {key: row.get(key) for key in ("type", "title", "target", "proposal", "status")} for row in result.proposals
    ]
    return {
        "ok": result.ok,
        "page": result.page,
        "copy": result.copy,
        "title": result.title,
        "source_kind": result.source_kind,
        "entity_uri": result.entity_uri,
        "entity_page": result.entity_page,
        "frontmatter_parsed": result.frontmatter_parsed,
        "written": list(result.written),
        "indexes_updated": list(result.indexes_updated),
        "proposals": proposals,
        "warnings": warnings,
        "refusals": list(result.refusals),
    }


def query_brief_payload(brief: QueryBrief) -> dict[str, object]:
    """Render a claude_code-backend query brief: retrieval only, no answer.

    ``retrieval`` names the ranking that ran (``hybrid`` or ``lexical``);
    ``refusal`` is ``unknown-page`` when the pinned ``page`` names no concept.
    """
    return {
        "query": brief.query,
        "top_pages": [
            {"path": page.path, "excerpt": page.excerpt, "search_scores": dict(page.search_scores)}
            for page in brief.top_pages
        ],
        "retrieval": brief.retrieval,
        "page": brief.page,
        "refusal": brief.refusal,
        "warnings": list(brief.warnings),
    }


def query_payload(result: QueryResult) -> dict[str, object]:
    """Render a completed bedrock/vercel query result."""
    return {
        "answer": result.answer,
        "citations": list(result.citations),
        "pages_drilled": result.pages_drilled,
        "search_scores": {page: dict(scores) for page, scores in result.search_scores.items()},
        "path": result.path,
        "fallback_error": result.fallback_error,
    }


def lint_payload(report: LintReport) -> dict[str, object]:
    """Render both lint streams with their field-level public contracts."""
    mechanical = [
        {
            "lane": lane.name,
            "findings": [
                {
                    "code": finding.code,
                    "severity": finding.severity,
                    "message": finding.message,
                    "spec": finding.spec,
                    "path": finding.path,
                    "line": finding.line,
                }
                for finding in lane.report.findings
            ],
        }
        for lane in report.mechanical
    ]
    semantic = [
        {"group": item.group, "message": item.message, "page": item.page, "model": item.model}
        for item in report.semantic
    ]
    backlog = report.open_proposals
    payload: dict[str, object] = {
        "ok": report.ok,
        "mechanical": mechanical,
        "semantic": semantic,
        "open_proposals": {
            "count": backlog.count,
            "oldest": None if backlog.oldest is None else backlog.oldest.isoformat(),
            "malformed": backlog.malformed,
            "ages": dict(backlog.ages),
        },
        "errors": list(report.errors),
        "diagnostics": list(report.diagnostics),
    }
    coverage = report.source_drain
    if coverage is not None:
        payload["source_drain"] = {
            "sources": coverage.sources,
            "drained": coverage.drained,
            "items": coverage.items,
            "landed": coverage.landed,
            "dropped": coverage.dropped,
            "pending": coverage.pending,
        }
    return payload


def wiki_lint_payload(report: LintReport) -> dict[str, object]:
    """`/v1/wiki/lint`: the mechanical half only, with finding counts."""
    findings = [finding for lane in report.mechanical for finding in lane.report.findings]
    return {
        **lint_payload(report),
        "semantic": None,
        "counts": {
            "errors": sum(1 for f in findings if f.severity == "error"),
            "warnings": sum(1 for f in findings if f.severity == "warn"),
            "by_code": dict(sorted(Counter(f.code for f in findings).items())),
        },
    }


def drift_brief_payload(brief: DriftBrief) -> dict[str, object]:
    """Render a claude_code-backend drift brief: candidates and targets, no verdicts."""
    return {
        "targets": [
            {
                "concept_id": target.concept_id,
                "title": target.title,
                "kind": target.kind,
                "candidates": [
                    {
                        "concept_id": c.concept_id,
                        "resource": c.resource,
                        "title": c.title,
                        "narrative": c.narrative,
                        "last_updated_commit": c.last_updated_commit,
                        "changed_files": list(c.changed_files),
                    }
                    for c in target.candidates
                ],
            }
            for target in brief.targets
        ],
    }


def drift_payload(result: PropagateResult) -> dict[str, object]:
    """Render a completed bedrock/vercel drift propagation run."""
    return {
        "entities_considered": result.entities_considered,
        "pages_judged": result.pages_judged,
        "pages_stale": result.pages_stale,
        "pages_skipped_settled": result.pages_skipped_settled,
        "findings": [
            {
                "target": f.target,
                "target_title": f.target_title,
                "entity_id": f.entity_id,
                "entity_title": f.entity_title,
                "detected_commit": f.detected_commit,
                "rationale": f.rationale,
            }
            for f in result.findings
        ],
        "plans": [
            {
                "target": plan.target,
                "proposal": plan.proposal,
                "ok": plan.ok,
                "is_empty": plan.is_empty,
                "refusals": [{"path": r.path, "kind": r.kind, "detail": r.detail} for r in plan.refusals],
            }
            for plan in result.plans
        ],
        "errors": list(result.errors),
        "dry_run": result.dry_run,
    }


def stats_payload(stats: WikiStats) -> dict[str, object]:
    """Render structural graph statistics with explicit hub rows."""

    def hub(entry: HubEntry) -> dict[str, object]:
        return {"page": entry.page, "degree": entry.degree}

    return {
        "total_pages": stats.total_pages,
        "total_edges": stats.total_edges,
        "component_count": stats.component_count,
        "top_outbound_hubs": [hub(entry) for entry in stats.top_outbound_hubs],
        "top_inbound_hubs": [hub(entry) for entry in stats.top_inbound_hubs],
        "orphans": list(stats.orphans),
        "sinks": list(stats.sinks),
    }


def proposal_payload(
    proposal: Proposal, *, mode: str, type_name: str | None = None, type_refusal: Refusal | None = None
) -> dict[str, object]:
    """Render one parsed proposal without its internal identity fields.

    *mode* (`create` or `update`) is derived by core from the bundle, which
    wire never reads.
    """
    return {
        "member": proposal.member,
        "target": proposal.target,
        "target_type": proposal.target_type,
        "type": type_name,
        "type_refusal": None
        if type_refusal is None
        else {"path": type_refusal.path, "kind": type_refusal.kind, "detail": type_refusal.detail},
        "title": proposal.title,
        "description": proposal.description,
        "page_status": proposal.page_status,
        "mode": mode,
        "sources": [dict(source) for source in proposal.sources],
        "verified": [dict(entry) for entry in proposal.verified],
        "superseded_by": proposal.superseded_by,
        "malformed": proposal.malformed,
    }


def _proposal_refusal(refusal: ProposalRefusal) -> dict[str, object]:
    return {"path": refusal.path, "kind": refusal.kind, "detail": refusal.detail}


def _proposal_write(write: Write) -> dict[str, object]:
    """Planned key assignments only: body text and a create's whole document are never projected."""
    return {"member": write.member, "mode": write.mode, "frontmatter": jsonable(dict(write.frontmatter))}


def _proposal_application(result: ProposalApplyResult | None) -> dict[str, object]:
    """The mutation keys shared by proposal decision and filing projections."""
    return {
        "written": [] if result is None else list(result.written),
        "applied": result is not None,
        "rolled_back": False,
        "failures": []
        if result is None
        else [f"{failure.path}: {failure.kind} -- {failure.error}" for failure in result.failed],
    }


def proposal_decide_payload(run: ProposalDecideRun) -> dict[str, object]:
    """`gw wiki proposal approve|reject|supersede --json`, and serve's decide route."""
    return {
        "target": run.target,
        "proposal": run.proposal,
        "decision": run.decision,
        "ok": run.ok,
        "refusals": [_proposal_refusal(refusal) for refusal in run.refusals],
        "writes": [] if run.plan is None or run.refusals else [_proposal_write(write) for write in run.plan.writes],
        **_proposal_application(run.result),
        "commit": commit_payload(run.commit),
    }


def section_write_payload(run: SectionWriteRun) -> dict[str, object]:
    """`gw wiki section write --json`, and serve's `/v1/wiki/section`: one `##` section's before and after."""
    return {
        "id": run.id,
        "heading": run.heading,
        "before": run.before,
        "after": run.after,
        "refusal": run.refusal,
        "applied": run.applied,
        "rolled_back": False,
        "written": list(run.written),
        "failures": list(run.failures),
        "commit": commit_payload(run.commit),
    }


def section_write_refused_reason(payload: Mapping[str, Any]) -> Literal["unresolved", "refused"]:
    """The envelope reason for a section write whose verdict is `refused`, for the CLI and serve alike.

    A page id naming nothing is `unresolved`. It never decides whether the write fails.
    """
    return "unresolved" if payload["refusal"] == "unknown-page" else "refused"


def proposal_file_payload(run: ProposalFileRun) -> dict[str, object]:
    """`gw wiki proposal file --json`."""
    return {
        "type": run.type_name,
        "target": run.target,
        "proposal": run.proposal,
        "ok": run.ok,
        "refusals": [_proposal_refusal(refusal) for refusal in run.refusals],
        "writes": [] if run.refusals else [_proposal_write(write) for write in run.plan.writes],
        **_proposal_application(run.result),
    }


def tag_inventory_payload(result: TagInventory) -> dict[str, object]:
    """Every tag the vault carries, with page counts sorted by tag."""
    return {
        "total_tags": len(result.counts),
        "tagged_pages": len({concept for ids in result.concepts.values() for concept in ids}),
        "untagged_pages": len(result.untagged),
        "counts": dict(sorted(result.counts.items())),
        "skipped": [{"path": s.path, "reason": s.reason, "detail": s.detail} for s in result.skipped],
    }


def tags_undeclared_payload(missing: Sequence[str]) -> dict[str, object]:
    """The gate's answer: every tag the vocabulary does not know."""
    return {"undeclared": list(missing)}


def proposals_payload(listings: Sequence[ProposalListing]) -> list[dict[str, object]]:
    """`gw wiki proposals --json` and `/v1/wiki/proposals`."""
    return [
        proposal_payload(
            listing.proposal, mode=listing.mode, type_name=listing.type_name, type_refusal=listing.type_refusal
        )
        for listing in listings
    ]


def proposal_checks_payload(result: ProposalChecks) -> dict[str, object]:
    """`/v1/wiki/proposal/checks`: the mechanical review checks for one proposal."""
    return {
        "target": result.target,
        "proposal": result.proposal,
        "checks": [
            {"id": check.id, "status": check.status, "findings": list(check.findings)} for check in result.checks
        ],
        "refusal": result.refusal,
    }


def proposal_preview_payload(result: ProposalPreview) -> dict[str, object]:
    """`/v1/wiki/proposal/preview`: the page a proposal would produce and its diff against the target."""
    return {
        "target": result.target,
        "proposal": result.proposal,
        "mode": result.mode,
        "member": result.member,
        "rendered": result.rendered,
        "base": result.base,
        "diff": result.diff,
        "refusals": [_proposal_refusal(refusal) for refusal in result.refusals],
        "refusal": result.refusal,
    }


def _tree_node(node: TreeNode) -> dict[str, object]:
    return {
        "heading": node.heading,
        "level": node.level,
        "generated": node.generated,
        "pages": [{"id": page.id, "title": page.title, "type": page.type} for page in node.pages],
        "sections": [_tree_node(child) for child in node.children],
    }


def wiki_tree_payload(tree: WikiTree) -> dict[str, object]:
    """`/v1/wiki/tree`: the root index's sections, `###` nested under `##`."""
    return {"sections": [_tree_node(node) for node in tree.sections]}


def _claim_row(row: ClaimRow) -> dict[str, object]:
    return row.to_json()


def claims_refresh_payload(result: ClaimsRefresh) -> dict[str, object]:
    """`gw wiki claims refresh`: what the refresh did, and every skipped entry."""
    return {
        "rebuilt": result.rebuilt,
        "reason": result.reason,
        "pages": result.pages,
        "extracted": result.extracted,
        "pruned": result.pruned,
        "skipped": [{"page": s.page, "key": s.key, "index": s.index, "reason": s.reason} for s in result.skipped],
    }


def claims_rows_payload(result: ClaimsShow) -> dict[str, object]:
    """`gw wiki claims show <uri>`: the rows about exactly that URI."""
    return {"uri": result.uri, "rows": [_claim_row(row) for row in result.rows]}


def claims_closure_payload(run: ClaimsClosureRun) -> dict[str, object]:
    """`gw wiki claims closure <work-path>`: the closure, then the rows it admits in tier order."""
    return {
        "path": run.path,
        "repo": run.repo,
        "affects": list(run.affects),
        "closure": [{"uri": e.uri, "tier": e.tier, "why": e.why} for e in run.closure.entries],
        "warnings": list(run.closure.warnings),
        "matched": [{"tier": m.tier, "uri": m.uri, "why": m.why, "row": _claim_row(m.row)} for m in run.matched],
        "total_tokens": run.total_tokens,
        "refusal": run.refusal,
        "detail": run.detail,
    }
