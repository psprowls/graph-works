"""The separate OrcaPort adapter: exact argv and projected values."""

from __future__ import annotations

import json

import pytest
from orca_fakes import FakeRunner
from subagents_io.backend import BackendError
from workflow_orca._cli import OrcaCliError, OrcaResult
from workflow_orca.port import OrcaCliPort


def port(routes: list[tuple[tuple[str, ...], str]]) -> tuple[OrcaCliPort, FakeRunner]:
    runner = FakeRunner(routes)
    return OrcaCliPort(run=runner), runner


def test_repo_list_projects_ids_and_paths():
    p, runner = port([(("repo", "list"), "repo_list")])
    assert p.repo_list() == [{"id": "repo_1", "path": "/repo"}]
    assert runner.calls == [("orca", "repo", "list", "--json")]


@pytest.mark.parametrize("repo", [{"worktreeBasePath": "/worktrees"}, {}, None, {"worktreeBasePath": 42}])
def test_port_repo_show_reads_base_path(repo):
    calls = []

    def runner(argv):
        calls.append(tuple(argv))
        return OrcaResult(0, json.dumps({"ok": True, "result": {"repo": repo}}), "")

    assert OrcaCliPort(run=runner).repo_show("path:/repo") == (
        "/worktrees" if repo == {"worktreeBasePath": "/worktrees"} else None
    )
    assert calls == [("orca", "repo", "show", "--repo", "path:/repo", "--json")]


@pytest.mark.parametrize("parent", [None, "path:/parent"])
def test_port_worktree_set_argv(parent):
    p, runner = port([(("worktree", "set"), "terminal_send")])
    p.worktree_set("path:/child", display_name="feature-placement-verb", parent=parent)
    expected = ["orca", "worktree", "set", "--worktree", "path:/child"]
    if parent is not None:
        expected.extend(("--parent-worktree", "path:/parent"))
    expected.extend(("--display-name", "feature-placement-verb", "--json"))
    assert runner.calls == [tuple(expected)]


def test_worktree_show_strips_refs_heads():
    p, runner = port([(("worktree", "show"), "worktree_show_renamed")])
    row = p.worktree_show("id:x")
    assert row is not None
    assert row == {
        "id": "a5d7cb85-fc68-4596-bffd-ecf75466124a::/Users/pat/orca/workspaces/graph-works/child",
        "repo_id": "a5d7cb85-fc68-4596-bffd-ecf75466124a",
        "path": "/Users/pat/orca/workspaces/graph-works/child",
        "branch": "psprowls/child",
        "display_name": "bug/child",
        "is_main": False,
        "parent_id": None,
        "comment": None,
    }
    assert runner.calls[-1] == ("orca", "worktree", "show", "--worktree", "id:x", "--json")


def test_worktree_list_projects_every_row_with_its_comment():
    p, runner = port([(("worktree", "list"), "worktree_list")])
    rows = p.worktree_list("repo_1")
    assert runner.calls == [("orca", "worktree", "list", "--repo", "id:repo_1", "--json")]
    assert [(r["path"], r["branch"], r["is_main"], r["comment"]) for r in rows] == [
        ("/Users/pat/Personal/graph-works/gw", "main", True, ""),
        (
            "/Users/pat/orca/workspaces/gw/gw-reader-3c9f2e1d",
            None,
            False,
            "gw-reader:3c9f2e1d5b7a4c6e8d0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d",
        ),
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"truncated": True},
        {"totalCount": 3},
        {"hostScope": {"hostIds": [], "omittedHostIds": ["local"]}},
        {"hostScope": None},
        {"worktrees": None},
    ],
    ids=lambda change: next(iter(change)),
)
def test_worktree_list_refuses_an_incomplete_inventory(change):
    def incomplete(argv):
        result = {
            "worktrees": [{"id": "r::/a", "repoId": "r", "path": "/a", "comment": ""}],
            "totalCount": 1,
            "truncated": False,
            "hostScope": {"hostIds": ["local"], "omittedHostIds": []},
            **change,
        }
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    with pytest.raises(OrcaCliError, match="incomplete worktree inventory") as caught:
        OrcaCliPort(run=incomplete).worktree_list("r")
    assert caught.value.argv == ("orca", "worktree", "list", "--repo", "id:r", "--json")


def test_worktree_list_reads_a_commentless_row_through_show():
    def runner(argv):
        if argv[1:3] == ("worktree", "list"):
            result = {
                "worktrees": [{"id": "r::/a", "repoId": "r", "path": "/a"}],
                "totalCount": 1,
                "truncated": False,
                "hostScope": {"hostIds": ["local"], "omittedHostIds": []},
            }
        else:
            assert argv == ("orca", "worktree", "show", "--worktree", "path:/a", "--json")
            result = {"worktree": {"id": "r::/a", "repoId": "r", "path": "/a", "comment": "gw-reader:x"}}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    [row] = OrcaCliPort(run=runner).worktree_list("r")
    assert row["comment"] == "gw-reader:x"


def test_worktree_list_show_fallback_that_finds_nothing_is_an_error():
    def runner(argv):
        if argv[1:3] == ("worktree", "list"):
            result = {
                "worktrees": [{"id": "r::/a", "repoId": "r", "path": "/a"}],
                "totalCount": 1,
                "truncated": False,
                "hostScope": {"hostIds": ["local"], "omittedHostIds": []},
            }
        else:
            result = {"worktree": None}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    with pytest.raises(OrcaCliError, match="cannot inspect a listed worktree"):
        OrcaCliPort(run=runner).worktree_list("r")


def test_worktree_set_status_uses_an_id_selector():
    p, runner = port([(("worktree", "set"), "terminal_send")])
    p.worktree_set_status("child", "done")
    assert runner.calls == [
        ("orca", "worktree", "set", "--worktree", "id:child", "--workspace-status", "done", "--json"),
    ]


def test_task_list_keeps_full_specs_and_marks_truncation():
    p, runner = port([(("task-list",), "task_list")])
    rows = p.task_list("run_1")
    assert len(rows) == 3
    assert rows[0]["spec"] == "Run /graph-wiki:next 2026-08-13-test-gap-code-wiki-smoke-script."
    assert rows[0]["title"] == "2026-08-13-test-gap-code-wiki-smoke-script#execute"
    assert runner.calls == [("orca", "orchestration", "task-list", "--run", "run_1", "--json", "--full")]


def test_task_list_truncated_spec_is_unknown():
    def truncated(argv):
        return OrcaResult(
            0,
            json.dumps(
                {
                    "ok": True,
                    "result": {
                        "tasks": [
                            {
                                "id": "task_1",
                                "task_title": "k",
                                "spec": "partial",
                                "spec_truncated": True,
                            }
                        ]
                    },
                }
            ),
            "",
        )

    assert OrcaCliPort(run=truncated).task_list("run_1")[0]["spec"] is None


def test_task_create_parses_result_task_id():
    p, runner = port([(("task-create",), "task_create")])
    assert p.task_create("run_1", spec="S\n", title="k", display_name="w · execute") == "task_new0000001"
    argv = runner.calls[-1]
    assert argv == (
        "orca",
        "orchestration",
        "task-create",
        "--run",
        "run_1",
        "--spec",
        "S\n",
        "--task-title",
        "k",
        "--display-name",
        "w · execute",
        "--json",
        "--full",
    )


def test_missing_task_create_id_raises_orca_cli_error():
    def missing(argv):
        return OrcaResult(0, json.dumps({"ok": True, "result": {"task": {}}}), "")

    with pytest.raises(OrcaCliError, match="no id"):
        OrcaCliPort(run=missing).task_create("run_1", spec="s", title="k", display_name="n")


def test_task_create_falls_back_to_top_level_id_when_task_is_empty():
    def top_level(argv):
        return OrcaResult(0, json.dumps({"ok": True, "result": {"task": {}, "id": "task_root"}}), "")

    assert OrcaCliPort(run=top_level).task_create("run_1", spec="s", title="k", display_name="n") == "task_root"


def test_task_update_uses_run_and_id():
    p, runner = port([(("task-update",), "terminal_send")])
    p.task_update("run_1", "task_1", "blocked")
    assert runner.calls[-1] == (
        "orca",
        "orchestration",
        "task-update",
        "--id",
        "task_1",
        "--status",
        "blocked",
        "--run",
        "run_1",
        "--json",
        "--full",
    )


def test_worker_start_reports_terminal_worktree_and_receipt():
    p, runner = port([(("worker-start",), "worker_start_effects")])
    started = p.worker_start(
        "run_1",
        "task_1",
        request={"agent": "claude", "model": None, "reasoning_effort": None},
        placement_argv=["--worktree", "path:/w"],
    )
    assert started == {
        "dispatch_id": "ctx_new000000001",
        "terminal": "term_effect0000001",
        "worktree_id": "repo1::/w",
        "state": "ready",
        "receipt_problem": None,
    }
    assert runner.calls[-1] == (
        "orca",
        "orchestration",
        "worker-start",
        "--task",
        "task_1",
        "--agent",
        "claude",
        "--run",
        "run_1",
        "--worktree",
        "path:/w",
        "--json",
        "--full",
    )


def test_worker_start_uses_agent_terminal_handle_when_present():
    p, _ = port([(("worker-start",), "worker_start")])
    started = p.worker_start("run_1", "task_1", request={"agent": "claude"}, placement_argv=[])
    assert started["terminal"] == "term_new00000000001"


def test_receipt_mismatch_is_reported_not_raised():
    p, _ = port([(("worker-start",), "worker_start_effects")])
    started = p.worker_start(
        "run_1", "task_1", request={"agent": "codex", "model": None, "reasoning_effort": None}, placement_argv=[]
    )
    assert started["receipt_problem"] and "agent" in started["receipt_problem"]


def test_worker_start_adds_model_and_effort_together():
    p, runner = port([(("worker-start",), "worker_start_effects")])
    p.worker_start(
        "run_1", "task_1", request={"agent": "claude", "model": "m", "reasoning_effort": "high"}, placement_argv=[]
    )
    assert runner.calls[-1][-6:] == ("--model", "m", "--effort", "high", "--json", "--full")


@pytest.mark.parametrize("retry_of", [None, "d-1"])
def test_worker_start_passes_retry_of(retry_of):
    p, runner = port([(("worker-start",), "worker_start_effects")])
    kwargs = {} if retry_of is None else {"retry_of": retry_of}
    p.worker_start(
        "run_1",
        "task_1",
        request={"agent": "claude", "model": "m", "reasoning_effort": None},
        placement_argv=["--worktree", "path:/w"],
        **kwargs,
    )
    argv = runner.calls[-1]
    if retry_of is None:
        assert "--retry-of" not in argv
    else:
        assert argv[-4:] == ("--retry-of", "d-1", "--json", "--full")
        assert argv.index("--retry-of") > argv.index("path:/w")


def test_failed_start_preserves_receipt_and_known_ids():
    body = {
        "ok": False,
        "result": {"dispatchId": "ctx_known", "taskId": "task_1"},
        "error": {"code": "launch_failed", "message": "failed", "details": {"workerState": "unknown"}},
    }

    def failed(argv):
        return OrcaResult(1, json.dumps(body), "")

    with pytest.raises(OrcaCliError) as caught:
        OrcaCliPort(run=failed).worker_start("run_1", "task_1", request={"agent": "claude"}, placement_argv=[])
    assert caught.value.receipt == body
    assert caught.value.details["dispatchId"] == "ctx_known"
    assert caught.value.details["taskId"] == "task_1"
    assert caught.value.details["workerState"] == "unknown"


def test_worker_list_follows_page_cursor():
    calls = []

    def pages(argv):
        calls.append(tuple(argv))
        cursor = "--cursor" in argv
        result = {
            "workers": [
                {
                    "dispatchId": "ctx_2" if cursor else "ctx_1",
                    "taskId": "task_1",
                    "workerState": "running",
                    "dispatchStatus": "dispatched",
                    "resource": {"worktreeId": "w"},
                }
            ],
            "page": {"hasMore": not cursor, "nextCursor": None if cursor else "cursor_2"},
        }
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    rows = OrcaCliPort(run=pages).worker_list("run_1")
    assert [row["dispatch_id"] for row in rows] == ["ctx_1", "ctx_2"]
    assert rows[0]["worktree_id"] == "w"
    assert calls == [
        ("orca", "orchestration", "worker-list", "--run", "run_1", "--json", "--full"),
        ("orca", "orchestration", "worker-list", "--run", "run_1", "--cursor", "cursor_2", "--json", "--full"),
    ]


@pytest.mark.parametrize(
    "cursor_field", [{}, {"nextCursor": None}, {"nextCursor": 42}, {"nextCursor": ""}, {"nextCursor": "  "}]
)
def test_worker_list_rejects_incomplete_page_without_usable_cursor(cursor_field):
    calls = []

    def incomplete_page(argv):
        calls.append(tuple(argv))
        assert len(calls) == 1, "an unusable cursor must not request another page"
        result = {
            "workers": [{"dispatchId": "ctx_1", "taskId": "task_1", "workerState": "running"}],
            "page": {"hasMore": True, **cursor_field},
        }
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    with pytest.raises(OrcaCliError, match="nextCursor") as caught:
        OrcaCliPort(run=incomplete_page).worker_list("run_1")
    assert caught.value.argv == ("orca", "orchestration", "worker-list", "--run", "run_1", "--json", "--full")
    assert calls == [caught.value.argv]


def test_worker_show_reads_snake_case_heartbeat():
    p, runner = port([(("worker-show",), "worker_show_live")])
    assert p.worker_show("ctx_320c498114b8") == {
        "worktree_id": None,
        "terminal": "term_ff2faacf-db5b-43ad-b05b-c6dfee58eb53",
        "last_heartbeat_at": "2026-08-13T18:38:36Z",
    }
    assert runner.calls[-1] == (
        "orca",
        "orchestration",
        "worker-show",
        "--dispatch",
        "ctx_320c498114b8",
        "--json",
        "--full",
    )


def test_worker_read_counts_messages():
    p, runner = port([(("worker-read",), "worker_read_empty")])
    assert p.worker_read("ctx", limit=5)["message_count"] == 0
    assert runner.calls[-1] == (
        "orca",
        "orchestration",
        "worker-read",
        "--dispatch",
        "ctx",
        "--limit",
        "5",
        "--json",
        "--full",
    )
    p, _ = port([(("worker-read",), "worker_read_transcript")])
    assert p.worker_read("ctx", limit=5) == {
        "source": "transcript",
        "message_count": 1,
        "source_exact": False,
        "window_complete": False,
        "messages": [{"role": "tool", "text": ""}],
    }


def test_worker_read_keeps_role_and_text_blocks_only():
    p, runner = port([(("worker-read",), "worker_read_receipt")])
    read = p.worker_read("ctx", limit=200)
    assert runner.calls[-1] == (
        "orca",
        "orchestration",
        "worker-read",
        "--dispatch",
        "ctx",
        "--limit",
        "200",
        "--json",
        "--full",
    )
    assert read["source"] == "transcript"
    assert read["source_exact"] is True and read["window_complete"] is True
    assert read["message_count"] == 4
    assert [m["role"] for m in read["messages"]] == ["user", "assistant", "tool", "assistant"]
    assert read["messages"][0]["text"] == "…prompt…"
    assert read["messages"][1]["text"] == (
        "GW-RECEIPT v1 task=task_1 dispatch=ctx_1 key=k token=0123456789abcdef\nStarting."
    )
    assert read["messages"][2]["text"] == "" and read["messages"][3]["text"] == ""


@pytest.mark.parametrize("clipping", [["message_limit_or_scan_window"], None, "x", [1], ["transcript_payload", False]])
def test_worker_read_window_is_incomplete_unless_proven(clipping):
    def response(argv):
        result = {"source": "transcript", "sourceExact": True, "transcript": {"messages": []}}
        if clipping is not None:
            result["clipping"] = clipping
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    assert OrcaCliPort(run=response).worker_read("ctx", limit=5)["window_complete"] is False


@pytest.mark.parametrize("source_exact", [None, False, 1, "true", [], {}])
def test_worker_read_source_is_exact_only_for_literal_true(source_exact):
    def response(argv):
        result = {"source": "transcript", "sourceExact": source_exact, "clipping": [], "transcript": {"messages": []}}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    read = OrcaCliPort(run=response).worker_read("ctx", limit=5)
    assert read["source_exact"] is False
    assert read["window_complete"] is True


def test_worker_read_joins_text_blocks_and_preserves_missing_roles():
    def response(argv):
        result = {
            "source": "transcript",
            "sourceExact": True,
            "clipping": [],
            "transcript": {
                "messages": [
                    {
                        "blocks": [
                            {"type": "text", "text": "first"},
                            {"type": "image"},
                            {"type": "text", "text": "second"},
                        ]
                    },
                    {"role": None},
                ]
            },
        }
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    read = OrcaCliPort(run=response).worker_read("ctx", limit=5)
    assert read["messages"] == [{"role": None, "text": "first\nsecond"}, {"role": None, "text": ""}]


@pytest.mark.parametrize("messages", [None, {}, [None], ["text"]])
def test_worker_read_rejects_malformed_message_arrays(messages):
    def response(argv):
        result = {"source": "transcript", "transcript": {"messages": messages}}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    with pytest.raises(OrcaCliError, match="transcript message array"):
        OrcaCliPort(run=response).worker_read("ctx", limit=5)


@pytest.mark.parametrize(
    "change",
    [
        {"role": 1},
        {"role": False},
        {"role": []},
        {"blocks": "text"},
        {"blocks": None},
        {"blocks": {}},
        {"blocks": ["text"]},
        {"blocks": [None]},
        {"blocks": [{}]},
        {"blocks": [{"type": 1}]},
        {"blocks": [{"type": "text"}]},
        {"blocks": [{"type": "text", "text": None}]},
        {"blocks": [{"type": "text", "text": 1}]},
    ],
)
def test_worker_read_rejects_malformed_roles_and_blocks(change):
    def response(argv):
        receipt = {"type": "text", "text": "GW-RECEIPT v1 task=task_1 dispatch=ctx_1 key=k token=0123456789abcdef"}
        messages = [{"role": "assistant", "blocks": [receipt]}, {"role": "assistant", "blocks": [], **change}]
        result = {"source": "transcript", "sourceExact": True, "clipping": [], "transcript": {"messages": messages}}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    with pytest.raises(OrcaCliError, match="transcript message array"):
        OrcaCliPort(run=response).worker_read("ctx", limit=5)


def test_terminal_send_is_a_bare_enter():
    p, runner = port([(("terminal", "send"), "terminal_send")])
    p.terminal_send_enter("term_1")
    assert runner.calls[-1] == ("orca", "terminal", "send", "--terminal", "term_1", "--text", "", "--enter", "--json")


def test_a_failed_call_raises_orca_cli_error():
    def refuse(argv):
        body = {"id": "x", "ok": False, "error": {"code": "task_not_found", "message": "no such task"}}
        return OrcaResult(returncode=1, stdout=json.dumps(body), stderr="")

    p = OrcaCliPort(run=refuse)
    with pytest.raises(OrcaCliError, match="task_not_found"):
        p.task_update("run_1", "task_missing", "blocked")


@pytest.mark.parametrize("field", ["lastHeartbeatAt", "last_heartbeat_at"])
@pytest.mark.parametrize("value", [None, "2026-09-26T00:00:00Z"])
def test_worker_show_preserves_explicit_heartbeat_evidence(field, value):
    def response(argv):
        return OrcaResult(0, json.dumps({"ok": True, "result": {"dispatch": {field: value}}}), "")

    assert OrcaCliPort(run=response).worker_show("ctx")["last_heartbeat_at"] == value


def test_degraded_worker_read_stays_inconclusive_without_transcript():
    def response(argv):
        return OrcaResult(0, json.dumps({"ok": True, "result": {"source": "terminal"}}), "")

    assert OrcaCliPort(run=response).worker_read("ctx", limit=5) == {
        "source": "terminal",
        "message_count": 0,
        "source_exact": False,
        "window_complete": False,
        "messages": [],
    }


def test_check_wait_argv_without_ack():
    p, runner = port([(("check", "--wait"), "check_batch")])
    p.check_wait("run_1", types="worker_done,escalation,question", timeout_ms=600000, ack=None)
    assert runner.calls == [
        (
            "orca",
            "orchestration",
            "check",
            "--run",
            "run_1",
            "--wait",
            "--types",
            "worker_done,escalation,question",
            "--timeout-ms",
            "600000",
            "--json",
            "--full",
        )
    ]


def test_check_wait_argv_with_ack():
    p, runner = port([(("check", "--wait"), "check_batch")])
    p.check_wait("run_1", types="worker_done", timeout_ms=5000, ack="dlv_prev")
    assert runner.calls[-1] == (
        "orca",
        "orchestration",
        "check",
        "--run",
        "run_1",
        "--wait",
        "--types",
        "worker_done",
        "--timeout-ms",
        "5000",
        "--ack",
        "dlv_prev",
        "--json",
        "--full",
    )


def test_check_wait_projects_messages():
    p, _ = port([(("check", "--wait"), "check_batch")])
    delivery = p.check_wait("run_1", types="worker_done", timeout_ms=1, ack=None)
    assert delivery["delivery_id"] == "dlv_0000000000a1"
    assert [m["type"] for m in delivery["messages"]] == ["worker_done", "question", "escalation", "heartbeat"]
    first = delivery["messages"][0]
    assert first == {
        "id": "msg_b84fb919772e",
        "type": "worker_done",
        "subject": "wiki_smoke.py closes the coverage gap",
        "body": "Added scripts/wiki_smoke.py and its tests.",
        "from_": "term_10fb90d2-9735-42b5-84a0-dc73a7e1a66a",
        "created_at": "2026-08-13T18:31:58Z",
        "payload": {
            "taskId": "task_5ca8c19ffa5e",
            "dispatchId": "ctx_817ed5bf5986",
            "outcome": "succeeded",
            "filesModified": ["scripts/wiki_smoke.py", "scripts/tests/test_wiki_smoke.py"],
            "reportPath": None,
        },
        "payload_raw": None,
    }


def test_check_wait_decodes_a_string_payload():
    p, _ = port([(("check", "--wait"), "check_heartbeat_only")])
    [message] = p.check_wait("run_1", types="worker_done", timeout_ms=1, ack=None)["messages"]
    assert message["payload"] == {
        "taskId": "task_338800a1fa14",
        "dispatchId": "ctx_320c498114b8",
        "phase": "implementing",
    }
    assert message["payload_raw"] is None


def test_check_wait_empty_batch_has_no_delivery_id():
    p, _ = port([(("check", "--wait"), "check_timeout")])
    assert p.check_wait("run_1", types="worker_done", timeout_ms=1, ack=None) == {
        "delivery_id": None,
        "messages": [],
    }


@pytest.mark.parametrize(
    ("raw", "payload", "payload_raw"),
    [
        ("{not json", None, "{not json"),
        ("[1, 2]", None, "[1, 2]"),
        (7, None, "7"),
        (None, {}, None),
        ({"a": 1}, {"a": 1}, None),
    ],
    ids=["undecodable-string", "string-non-object", "non-string-scalar", "null", "historical-mapping"],
)
@pytest.mark.parametrize("nowait", [False, True])
def test_check_payload_decoding(raw, payload, payload_raw, nowait):
    def batch(argv):
        message = {"id": "m1", "type": "worker_done", "payload": raw}
        result = {"deliveryId": "dlv_1", "messages": [message]}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    port = OrcaCliPort(run=batch)
    result = port.check_nowait("r") if nowait else port.check_wait("r", types="t", timeout_ms=1, ack=None)
    [message] = result["messages"]
    assert (message["payload"], message["payload_raw"]) == (payload, payload_raw)
    assert (message["subject"], message["body"], message["from_"], message["created_at"]) == (None, None, None, None)


@pytest.mark.parametrize("messages", [None, "bad", {}, ["junk"], [{"id": "h", "type": "heartbeat"}, "junk"]])
def test_check_wait_refuses_unreadable_message_container_or_row(messages):
    def batch(argv):
        result = {"deliveryId": "dlv_1", "messages": messages}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    with pytest.raises(OrcaCliError, match=r"malformed.*messages"):
        OrcaCliPort(run=batch).check_wait("r", types="t", timeout_ms=1, ack=None)


def test_check_wait_refuses_missing_messages_even_with_delivery_id():
    def batch(argv):
        return OrcaResult(0, json.dumps({"ok": True, "result": {"deliveryId": "dlv_1"}}), "")

    with pytest.raises(OrcaCliError, match=r"malformed.*messages"):
        OrcaCliPort(run=batch).check_wait("r", types="t", timeout_ms=1, ack=None)


def test_check_ack_argv():
    p, runner = port([(("check", "--ack"), "terminal_send")])
    p.check_ack("run_1", "dlv_1")
    assert runner.calls == [("orca", "orchestration", "check", "--run", "run_1", "--ack", "dlv_1", "--json", "--full")]


def test_run_use_argv():
    p, runner = port([(("run-use",), "terminal_send")])
    p.run_use("run_1")
    assert runner.calls == [("orca", "orchestration", "run-use", "--id", "run_1", "--json", "--full")]


def test_consumer_fenced_surfaces_as_the_error_code():
    p, _ = port([(("check", "--wait"), "check_consumer_fenced")])
    with pytest.raises(OrcaCliError) as caught:
        p.check_wait("run_43b63f0bdf2b", types="worker_done", timeout_ms=1, ack=None)
    assert caught.value.code == "consumer_fenced"


def test_worker_list_projects_release_state_and_terminal():
    p, _ = port([(("worker-list",), "worker_list")])
    rows = {row["dispatch_id"]: row for row in p.worker_list("run_1")}
    assert rows["ctx_000000000001"]["release_state"] == "released"
    assert rows["ctx_000000000001"]["terminal"] == "term_0000000000000001"
    assert rows["ctx_817ed5bf5986"]["release_state"] == "retained"
    assert rows["ctx_320c498114b8"]["release_state"] == "active"


def test_task_list_decodes_result():
    p, _ = port([(("task-list",), "task_list")])
    rows = {row["id"]: row for row in p.task_list("run_1")}
    assert rows["task_5ca8c19ffa5e"]["result"] is not None
    assert rows["task_5ca8c19ffa5e"]["result"]["provenance"] == "worker_report"
    assert rows["task_338800a1fa14"]["result"] is None


@pytest.mark.parametrize("raw", ["{bad", "[1]", 3, None], ids=["undecodable", "array", "number", "null"])
def test_task_list_unusable_result_is_none(raw):
    def listing(argv):
        result = {"tasks": [{"id": "task_1", "result": raw}]}
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    assert OrcaCliPort(run=listing).task_list("run_1")[0]["result"] is None


def test_liveness_projects_observation_without_binding_or_nudging():
    from datetime import UTC, datetime

    p, runner = port(
        [
            (("task-list",), "task_list"),
            (("worker-list",), "worker_list"),
            (("worker-show",), "worker_show_live_terminal"),
            (("worker-read",), "worker_read_latest"),
            (("worktree", "show"), "worktree_show_renamed"),
        ]
    )
    [row] = p.liveness("run_observe", now=datetime(2026, 9, 27, tzinfo=UTC))
    assert row["handle"] == "ctx_320c498114b8"
    assert set(row) == {
        "key",
        "handle",
        "state",
        "heartbeat_at",
        "heartbeat_age_s",
        "transcript_at",
        "transcript_age_s",
        "output_at",
        "output_age_s",
        "worktree_path",
        "progress",
        "notes",
        "terminal",
    }
    assert json.loads(json.dumps(row)) == row
    assert not any(token in call for call in runner.calls for token in ("run-use", "run-create", "send", "check"))
    for command in ("task-list", "worker-list"):
        [call] = runner.calls_matching(command)
        assert runner.argv_after("--run", call) == "run_observe"


RUN_Q = "run_q00000000001"


def question_port():
    return port(
        [
            (("inbox", "--terminal", f"run:{RUN_Q}"), "inbox_run_questions"),
            (("inbox", "--terminal", "dispatch:ctx_aaaaaaaaaaaa"), "inbox_dispatch_replies"),
            (("inbox", "--terminal", "dispatch:ctx_bbbbbbbbbbbb"), "inbox_dispatch_empty"),
            (("worker-list",), "worker_list_questions"),
        ]
    )


def test_pending_questions_reads_run_inbox_workers_then_live_asker_inboxes():
    p, runner = question_port()
    p.pending_questions(RUN_Q)
    assert runner.calls == [
        ("orca", "orchestration", "inbox", "--terminal", f"run:{RUN_Q}", "--limit", "1000", "--json", "--full"),
        ("orca", "orchestration", "worker-list", "--run", RUN_Q, "--json", "--full"),
        (
            "orca",
            "orchestration",
            "inbox",
            "--terminal",
            "dispatch:ctx_aaaaaaaaaaaa",
            "--limit",
            "1000",
            "--json",
            "--full",
        ),
        (
            "orca",
            "orchestration",
            "inbox",
            "--terminal",
            "dispatch:ctx_bbbbbbbbbbbb",
            "--limit",
            "1000",
            "--json",
            "--full",
        ),
    ]
    # ctx_dddddddddddd has ended: its inbox is never read.


def test_pending_questions_projects_the_join():
    p, _runner = question_port()
    result = p.pending_questions(RUN_Q)
    assert result["truncated"] is False
    assert [(q["label"], q["dispatch_id"], q["options"]) for q in result["questions"]] == [
        ("q-00b2", "ctx_bbbbbbbbbbbb", ["merge", "pr", "hold", "discard"]),
        ("q-00c3", "ctx_aaaaaaaaaaaa", ["approve", "changes"]),
    ]
    assert result["questions"][1]["ask_resource"] == "/work/feature-x/references/asks/spec-review-1.json"
    assert len(result["warnings"]) == 1 and "msg_0000000000d4" in result["warnings"][0]


def test_pending_never_reads_an_abandoned_askers_mailbox():
    calls = []
    base = question_port()[1]

    def runner(argv):
        calls.append(tuple(argv))
        if "worker-list" in argv:
            workers = [{"dispatchId": "ctx_bbbbbbbbbbbb", "workerState": "abandoned"}]
            return OrcaResult(0, json.dumps({"ok": True, "result": {"workers": workers}}), "")
        return base(argv)

    result = OrcaCliPort(run=runner).pending_questions(RUN_Q)
    assert result["questions"] == []
    assert any("ctx_bbbbbbbbbbbb" in w and "abandoned" in w for w in result["warnings"])
    assert not [c for c in calls if "dispatch:ctx_bbbbbbbbbbbb" in c]


def test_pending_a_full_dispatch_inbox_marks_the_read_truncated():
    def runner(argv):
        if "dispatch:ctx_aaaaaaaaaaaa" in argv:
            return OrcaResult(0, json.dumps({"ok": True, "result": {"messages": [], "count": 1000}}), "")
        return question_port()[1](argv)

    assert OrcaCliPort(run=runner).pending_questions(RUN_Q)["truncated"] is True


def test_pending_a_question_with_no_dispatch_reads_no_dispatch_inbox():
    inbox = {
        "messages": [
            {"id": "msg_nodisp1", "type": "question", "to_handle": f"run:{RUN_Q}", "body": "?", "payload": "{}"}
        ],
        "count": 1,
    }
    calls = []

    def runner(argv):
        calls.append(tuple(argv))
        if "inbox" in argv:
            return OrcaResult(0, json.dumps({"ok": True, "result": inbox}), "")
        return OrcaResult(0, json.dumps({"ok": True, "result": {"workers": []}}), "")

    result = OrcaCliPort(run=runner).pending_questions(RUN_Q)
    assert [q["dispatch_id"] for q in result["questions"]] == [None]
    assert [c for c in calls if any(str(a).startswith("dispatch:") for a in c)] == []


def test_pending_any_failed_read_raises_backend_error():
    for failing in ("run:", "worker-list", "dispatch:ctx_aaaaaaaaaaaa"):

        def runner(argv, failing=failing):
            if any(failing in str(a) for a in argv):
                return OrcaResult(1, json.dumps({"ok": False, "error": {"code": "boom", "message": "x"}}), "")
            return question_port()[1](argv)

        with pytest.raises(BackendError):
            OrcaCliPort(run=runner).pending_questions(RUN_Q)


@pytest.mark.parametrize("state", [None, "future-state"])
def test_pending_reads_unknown_state_askers_from_later_worker_pages(state):
    calls = []
    base = question_port()[1]

    def runner(argv):
        calls.append(tuple(argv))
        if "worker-list" in argv:
            later = "--cursor" in argv
            result = {
                "workers": [{"dispatchId": "ctx_bbbbbbbbbbbb", "workerState": state}] if later else [],
                "page": {"hasMore": not later, "nextCursor": None if later else "page_2"},
            }
            return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")
        return base(argv)

    result = OrcaCliPort(run=runner).pending_questions(RUN_Q)
    assert [q["dispatch_id"] for q in result["questions"]] == ["ctx_bbbbbbbbbbbb"]
    assert calls[2] == (
        "orca",
        "orchestration",
        "worker-list",
        "--run",
        RUN_Q,
        "--cursor",
        "page_2",
        "--json",
        "--full",
    )
    assert calls[3:] == [
        (
            "orca",
            "orchestration",
            "inbox",
            "--terminal",
            "dispatch:ctx_bbbbbbbbbbbb",
            "--limit",
            "1000",
            "--json",
            "--full",
        )
    ]


def test_pending_failed_later_worker_page_raises_before_dispatch_reads():
    base = question_port()[1]

    def runner(argv):
        if "--cursor" in argv:
            return OrcaResult(1, '{"ok": false, "error": {"message": "later page failed"}}', "")
        if "worker-list" in argv:
            result = {"workers": [], "page": {"hasMore": True, "nextCursor": "page_2"}}
            return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")
        assert f"run:{RUN_Q}" in argv
        return base(argv)

    with pytest.raises(BackendError, match="later page failed"):
        OrcaCliPort(run=runner).pending_questions(RUN_Q)


def test_pending_full_run_inbox_preserves_truncation_after_dispatch_reads():
    base = question_port()[1]

    def runner(argv):
        response = base(argv)
        if f"run:{RUN_Q}" in argv:
            body = json.loads(response.stdout)
            body["result"]["count"] = 1000
            return OrcaResult(0, json.dumps(body), "")
        return response

    assert OrcaCliPort(run=runner).pending_questions(RUN_Q)["truncated"] is True


def test_terminal_send_text_types_a_prompt():
    p, runner = port([(("terminal", "send"), "terminal_send")])
    p.terminal_send_text("term_1", "Gate run r finished.")
    assert runner.calls[-1] == (
        "orca", "terminal", "send", "--terminal", "term_1", "--text", "Gate run r finished.", "--enter", "--json",
    )  # fmt: skip


def _terminal_create_runner(calls, body):
    def runner(argv):
        calls.append(tuple(argv))
        return OrcaResult(returncode=0, stdout=json.dumps(body), stderr="")

    return runner


CREATED = {"id": "x", "ok": True, "result": {"terminal": {"handle": "term_new", "tabId": "t1"}}}


def test_terminal_create_opens_a_background_tab_and_returns_the_handle():
    calls: list[tuple[str, ...]] = []
    p = OrcaCliPort(run=_terminal_create_runner(calls, CREATED))
    assert p.terminal_create("/work dir", command="gw loadout launch r", title="Reviewer") == "term_new"
    assert calls == [
        (
            "orca", "terminal", "create", "--worktree", "path:/work dir", "--title", "Reviewer",
            "--command", "gw loadout launch r", "--json",
        )
    ]  # fmt: skip


def test_terminal_create_focus_adds_the_flag():
    calls: list[tuple[str, ...]] = []
    p = OrcaCliPort(run=_terminal_create_runner(calls, CREATED))
    p.terminal_create("/w", command="c", title="t", focus=True)
    assert calls[0][-2:] == ("--focus", "--json")


def test_terminal_create_without_a_handle_raises():
    body = {"id": "x", "ok": True, "result": {"terminal": {}}}
    p = OrcaCliPort(run=_terminal_create_runner([], body))
    with pytest.raises(OrcaCliError, match="no handle"):
        p.terminal_create("/w", command="c", title="t")


@pytest.mark.parametrize("code", ["selector_not_found", "runtime_unavailable"])
def test_terminal_create_failure_surfaces_the_error_code(code):
    def refuse(argv):
        body = {"id": "x", "ok": False, "error": {"code": code, "message": "no"}}
        return OrcaResult(returncode=1, stdout=json.dumps(body), stderr="")

    with pytest.raises(OrcaCliError) as raised:
        OrcaCliPort(run=refuse).terminal_create("/w", command="c", title="t")
    assert raised.value.code == code


def test_check_nowait_argv_and_string_payload():
    calls = []

    def response(argv):
        calls.append(tuple(argv))
        return OrcaResult(
            0,
            json.dumps(
                {
                    "ok": True,
                    "result": {
                        "deliveryId": "d",
                        "messages": [{"id": "m", "type": "question", "payload": '{"taskId":"t"}'}],
                    },
                }
            ),
            "",
        )

    result = OrcaCliPort(run=response).check_nowait("r")
    assert calls == [("orca", "orchestration", "check", "--run", "r", "--json", "--full")]
    assert result["delivery_id"] == "d"
    assert result["messages"][0]["payload"] == {"taskId": "t"}


@pytest.mark.parametrize(
    "result", [{}, {"deliveryId": "d"}, {"messages": None}, {"messages": {}}, {"messages": ["bad"]}]
)
def test_check_nowait_refuses_malformed_messages(result):
    def response(argv):
        return OrcaResult(0, json.dumps({"ok": True, "result": result}), "")

    with pytest.raises(OrcaCliError, match="malformed check messages"):
        OrcaCliPort(run=response).check_nowait("r")
