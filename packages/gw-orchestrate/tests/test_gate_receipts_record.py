"""Appending a gate run to the owner's receipt through gw's committed mutation path."""

from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import replace
from datetime import date

import pytest
from gw_kernel import apply_init, plan_init
from gw_kernel.testing.transactions import init_git as _init_git
from gw_orchestrate import gate_index, gate_receipts
from gw_orchestrate.gate_receipts import (
    GateRun,
    UnitEntry,
    parse_gate_receipt,
    record_gate_run,
    render_receipt,
)
from gw_pipeline import mutate as mutation_owner
from gw_pipeline import transactions
from work_tracker_okf.retry import LostRacePolicy

TODAY = date(2026, 9, 28)
OWNER = "work/feature-example"
RUN = GateRun(
    run_id="20260928T120000Z-0a1b2c3d",
    repo="code",
    worktree="/w",
    head="b" * 40,
    tree="a" * 40,
    clean=True,
    tree_changed=False,
    scope="full",
    command="just check",
    names=(),
    exit=0,
    log_path="/w/.git/gw-gate/x/20260928T120000Z-0a1b2c3d.log",
    log_tail="ok",
    started="2026-09-28T12:00:00Z",
    duration_s=1.5,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


def setup(tmp_path, *, work_status="in-progress", phase="execute"):
    root = tmp_path / "workspace"
    root.mkdir()
    layout = apply_init(plan_init(root, today=TODAY, topic="Gate")).layout
    page = layout.bundle_dir / (OWNER + ".md")
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: Feature\ntitle: Example\nwork_status: {work_status}\nphase: {phase}\nowner: someone\n---\n\n"
        "Authored content.\n",
        encoding="utf-8",
        newline="\n",
    )
    _init_git(layout.root)
    return layout, OWNER


def receipt_file(layout, owner):
    return layout.bundle_dir / owner / "references" / "03-gate-receipts.md"


def test_first_run_creates_registers_and_commits(tmp_path):
    layout, owner = setup(tmp_path)
    result = record_gate_run(layout, owner, RUN, today=TODAY)
    assert result.refusal is None and result.changed
    assert parse_gate_receipt(receipt_file(layout, owner).read_text(encoding="utf-8")) == (owner, (RUN,))
    page = (layout.bundle_dir / f"{owner}.md").read_text(encoding="utf-8")
    assert "id: gate-receipts" in page and "[^gate-receipts]" in page
    assert git(layout.root, "status", "--porcelain") == ""
    assert "gate receipt" in git(layout.root, "log", "-1", "--format=%s")


def test_second_run_appends_and_keeps_the_first(tmp_path):
    layout, owner = setup(tmp_path)
    record_gate_run(layout, owner, RUN, today=TODAY)
    second = replace(RUN, run_id="20260928T130000Z-00000000", exit=1)
    record_gate_run(layout, owner, second, today=TODAY)
    assert parse_gate_receipt(receipt_file(layout, owner).read_text(encoding="utf-8"))[1] == (RUN, second)


def test_recording_the_same_run_twice_is_a_no_op(tmp_path):
    layout, owner = setup(tmp_path)
    record_gate_run(layout, owner, RUN, today=TODAY)
    again = record_gate_run(layout, owner, RUN, today=TODAY)
    assert again.refusal is None and not again.changed


@pytest.mark.parametrize("status", ["resolved", "wontfix", "superseded"])
def test_terminal_owner_refuses(tmp_path, status):
    layout, owner = setup(tmp_path, work_status=status, phase="done")
    assert record_gate_run(layout, owner, RUN, today=TODAY).refusal == "owner-terminal"


def test_recording_is_allowed_after_the_item_moved_to_finish(tmp_path):
    layout, owner = setup(tmp_path, phase="finish")
    assert record_gate_run(layout, owner, RUN, today=TODAY).refusal is None


def test_malformed_existing_receipt_is_refused_not_rewritten(tmp_path):
    layout, owner = setup(tmp_path)
    receipt = receipt_file(layout, owner)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text("---\ntype: Explanation\n---\n", encoding="utf-8", newline="\n")
    assert record_gate_run(layout, owner, RUN, today=TODAY).refusal == "malformed-receipt"
    assert receipt.read_text(encoding="utf-8") == "---\ntype: Explanation\n---\n"


def test_receipt_naming_another_owner_is_refused(tmp_path):
    layout, owner = setup(tmp_path)
    receipt = receipt_file(layout, owner)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(
        "---\ntype: Explanation\nreceipt_version: 1\nowner: work/other\nruns: []\n---\n", encoding="utf-8", newline="\n"
    )
    result = record_gate_run(layout, owner, RUN, today=TODAY)
    assert result.refusal == "malformed-receipt" and "work/other" in result.detail


def test_unknown_owner_refuses(tmp_path):
    layout, _ = setup(tmp_path)
    assert record_gate_run(layout, "work/nope", RUN, today=TODAY).refusal == "unknown-item"


def test_crlf_owner_page_keeps_its_line_endings_for_the_footnote(tmp_path):
    layout, owner = setup(tmp_path)
    page = layout.bundle_dir / f"{owner}.md"
    page.write_bytes(page.read_bytes().replace(b"\n", b"\r\n"))
    assert record_gate_run(layout, owner, RUN, today=TODAY).changed
    assert b"[^gate-receipts]: " in page.read_bytes()


def test_a_refused_transaction_reports_transaction_refused(tmp_path, monkeypatch):

    layout, owner = setup(tmp_path)

    class Refused:
        ok = False
        snapshot_retryable = False

        def __str__(self):
            return "refused"

    monkeypatch.setattr(mutation_owner, "apply_mutation", lambda *a, **k: Refused())
    result = record_gate_run(layout, owner, RUN, today=TODAY)
    assert result.refusal == "transaction-refused" and result.detail == "refused"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_append_to_v1_upgrades_and_preserves_old_run_bytes(tmp_path, newline):
    layout, owner = setup(tmp_path)
    receipt = receipt_file(layout, owner)
    v1 = render_receipt(owner, [RUN], created="2026-09-28").replace("receipt_version: 2", "receipt_version: 1")
    # Preserve authored YAML spelling and a comment, in addition to all old fields.
    v1 = v1.replace("exit: 0", "exit: 0 # original evidence").replace("\n", newline)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_bytes(v1.encode("utf-8"))
    old_block = v1[v1.index("runs:") :].split("---")[0].rstrip("\r\n").encode("utf-8")
    new_run = replace(
        RUN,
        run_id="20260928T120009Z-00000009",
        manifest_hash="d" * 64,
        units=(UnitEntry("lib", "1" * 64, True, exit=0, log_path="/l", duration_s=1.0),),
    )
    result = record_gate_run(layout, owner, new_run, today=TODAY)
    assert result.refusal is None and result.changed
    after = receipt.read_bytes()
    assert b"receipt_version: 2" in after
    assert old_block in after
    assert parse_gate_receipt(after.decode("utf-8"))[1] == (RUN, new_run)


def test_record_gate_run_writes_the_cache_through(tmp_path, monkeypatch):
    layout, owner = setup(tmp_path)
    assert record_gate_run(layout, owner, RUN, today=TODAY).refusal is None
    files = json.loads(gate_index.cache_path(layout.cache_dir).read_text(encoding="utf-8"))["files"]
    entry = files[f"{owner}/references/03-gate-receipts.md"]
    assert [run["run_id"] for run in entry["runs"]] == [RUN.run_id]

    def boom(text):
        raise AssertionError("re-parsed a write-through entry")

    monkeypatch.setattr(gate_receipts, "parse_gate_receipt", boom)
    found, warnings = gate_receipts.receipts(layout)
    assert warnings == () and [run.run_id for _, runs in found for run in runs] == [RUN.run_id]


def test_decision_writer_retries_snapshot_under_owner_lock(tmp_path, monkeypatch):
    layout, owner = setup(tmp_path)
    member = f"{owner}.md"
    page = layout.bundle_dir / member
    pristine = page.read_bytes()
    copy_entry, engine = transactions._copy_live_entry, mutation_owner.apply_mutation
    raced: list[str] = []
    attempts: list[int] = []
    sleeps: list[float] = []

    def race(root, copied, destination, **kwargs):
        copy_entry(root, copied, destination, **kwargs)
        if copied == member and not raced:
            raced.append(copied)
            page.write_bytes(pristine + b"\nForeign append.\n")

    def attempt(*args, **kwargs):
        attempts.append(len(attempts) + 1)
        # A fixed plan only applies if its preimage is true again.
        if len(attempts) == 2:
            page.write_bytes(pristine)
        return engine(*args, **kwargs)

    monkeypatch.setattr(transactions, "_copy_live_entry", race)
    monkeypatch.setattr(mutation_owner, "apply_mutation", attempt)
    monkeypatch.setitem(mutation_owner.apply_proposal.__kwdefaults__, "policy", LostRacePolicy(sleep=sleeps.append))

    results: list[gate_receipts.GateRecord] = []
    writer = threading.Thread(
        target=lambda: results.append(record_gate_run(layout, owner, RUN, today=TODAY)), daemon=True
    )
    writer.start()
    writer.join(10)

    assert not writer.is_alive(), "recording deadlocked under the owner lock"
    assert raced == [member]
    assert results[0].refusal is None and results[0].changed, results[0]
    assert (attempts, sleeps) == ([1, 2], [0.05])
    assert parse_gate_receipt(receipt_file(layout, owner).read_text(encoding="utf-8")) == (owner, (RUN,))
