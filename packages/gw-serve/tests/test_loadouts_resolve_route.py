"""`POST /v1/loadouts/resolve`: resolve or restore for a launch, end to end against a temporary workspace."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from gw_kernel.workspace.launch_snapshots import snapshots_dir
from gw_kernel.workspace.layout import WorkspaceLayout
from mutation_helpers import TOKEN, make_client, serve_workspace
from starlette.testclient import TestClient

PATH = "/v1/loadouts/resolve"


def _write(workspace: WorkspaceLayout, filename: str, text: str) -> Path:
    folder = workspace.root / "loadouts"
    folder.mkdir(exist_ok=True)
    path = folder / filename
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _snapshots(workspace: WorkspaceLayout) -> list[str]:
    folder = snapshots_dir(workspace)
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


def test_without_a_hash_it_resolves_writes_a_snapshot_and_replies_with_material_values_and_hash(
    client: TestClient, workspace: WorkspaceLayout
) -> None:
    _write(
        workspace,
        "reviewer.md",
        "---\nagent: claude\nmodel: opus\noutput_style: terse\nenv:\n  K: v\n---\n",
    )

    response = client.post(PATH, json={"name": "reviewer", "effort": "high", "initial_prompt": "go"})

    assert response.status_code == 200
    body = response.json()
    assert set(body["launch"]) == {"args", "plugin_dirs", "settings", "env", "warnings"}
    assert body["launch"]["args"] == ["--model", "opus", "--effort", "high", "go"]
    assert body["launch"]["settings"]["outputStyle"] == "terse"
    assert body["launch"]["warnings"] == []
    assert body["resolved"]["values"]["effort"] == "high"
    assert body["resolved"]["sources"]["effort"] == {"kind": "override", "file": None, "layer": None, "parent": None}
    assert body["restored"] is False
    assert _snapshots(workspace) == [f"{body['snapshot_hash']}.json"]
    assert body["snapshot_hash"] == body["resolved"]["content_hash"]


def test_an_empty_initial_prompt_renders_no_prompt(client: TestClient, workspace: WorkspaceLayout) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nmodel: opus\ninitial_prompt: old\n---\n")

    response = client.post(PATH, json={"name": "reviewer", "initial_prompt": ""})

    assert response.status_code == 200
    assert response.json()["launch"]["args"] == ["--model", "opus"]


def test_a_hash_with_a_snapshot_does_not_depend_on_the_loadout_file(
    client: TestClient, workspace: WorkspaceLayout
) -> None:
    file = _write(workspace, "reviewer.md", "---\nagent: claude\nmodel: opus\n---\n")
    first = client.post(PATH, json={"name": "reviewer"}).json()

    _write(workspace, "reviewer.md", "---\nagent: codex\nmodel: changed\n---\n")
    edited = client.post(PATH, json={"name": "reviewer", "snapshot_hash": first["snapshot_hash"]}).json()
    file.unlink()
    deleted = client.post(PATH, json={"name": "reviewer", "snapshot_hash": first["snapshot_hash"]}).json()

    assert edited["restored"] is True
    assert edited["launch"] == first["launch"] == deleted["launch"]
    assert edited["resolved"] == first["resolved"] == deleted["resolved"]
    assert edited["snapshot_hash"] == first["snapshot_hash"] == deleted["snapshot_hash"]
    assert _snapshots(workspace) == [f"{first['snapshot_hash']}.json"]


def test_a_hash_without_a_snapshot_resolves_again_with_a_warning_and_the_new_hash(
    client: TestClient, workspace: WorkspaceLayout
) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nmodel: opus\n---\n")
    missing = "c" * 64

    body = client.post(PATH, json={"name": "reviewer", "snapshot_hash": missing}).json()

    assert body["restored"] is False
    assert body["snapshot_hash"] != missing
    assert len(body["launch"]["warnings"]) == 1
    assert missing in body["launch"]["warnings"][0]
    assert _snapshots(workspace) == [f"{body['snapshot_hash']}.json"]


@pytest.mark.parametrize("snapshot_hash", ["../../x", "C" * 64, "", "c" * 63, "c" * 65, "g" * 64])
def test_a_malformed_snapshot_hash_is_a_client_error_and_writes_nothing(
    client: TestClient, workspace: WorkspaceLayout, snapshot_hash: str
) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\n---\n")

    response = client.post(PATH, json={"name": "reviewer", "snapshot_hash": snapshot_hash})

    assert response.status_code == 400
    assert response.json()["error"]["reason"] == "usage"
    assert not snapshots_dir(workspace).exists()


def test_the_resolved_part_masks_env_values_and_the_launch_material_keeps_them(
    client: TestClient, workspace: WorkspaceLayout
) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nenv:\n  TOKEN: s3cret\n---\n")
    _write(workspace, "coder.md", "---\nagent: codex\nenv:\n  TOKEN: s3cret\n---\n")

    claude = client.post(PATH, json={"name": "reviewer"}).json()
    codex = client.post(PATH, json={"name": "coder"}).json()

    assert claude["resolved"]["values"]["env"] == {"TOKEN": "<set>"}
    assert codex["resolved"]["values"]["env"] == {"TOKEN": "<set>"}
    assert claude["launch"]["settings"]["env"] == {"TOKEN": "s3cret"}
    assert codex["launch"]["env"] == {"TOKEN": "s3cret"}
    assert "s3cret" not in str(claude["resolved"]) + str(codex["resolved"])


@pytest.mark.parametrize("name", ["absent", "broken"])
def test_an_unknown_or_broken_loadout_is_a_client_error_with_findings_and_no_snapshot(
    client: TestClient, workspace: WorkspaceLayout, name: str
) -> None:
    _write(workspace, "broken.md", "---\nagent: nope\n---\n")

    response = client.post(PATH, json={"name": name})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["command"] == PATH
    assert error["payload"]["ok"] is False
    assert any(finding["severity"] == "error" for finding in error["payload"]["findings"])
    assert not snapshots_dir(workspace).exists()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"name": 3},
        {"name": "reviewer", "agent": "codex"},
        {"name": "reviewer", "model": 1},
    ],
)
def test_a_malformed_body_or_unknown_field_is_a_client_error_and_writes_nothing(
    client: TestClient, workspace: WorkspaceLayout, payload: dict[str, object]
) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\n---\n")

    response = client.post(PATH, json=payload)

    assert response.status_code == 400
    assert response.json()["error"]["reason"] == "usage"
    assert not snapshots_dir(workspace).exists()


def test_a_body_that_is_not_json_is_refused_with_415(client: TestClient, workspace: WorkspaceLayout) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\n---\n")

    response = client.post(PATH, content=b'{"name": "reviewer"}', headers={"Content-Type": "text/plain"})

    assert response.status_code == 415
    assert not snapshots_dir(workspace).exists()


def test_a_query_token_or_no_header_is_refused_with_401(tmp_path: Path) -> None:
    layout = serve_workspace(tmp_path)
    _write(layout, "reviewer.md", "---\nagent: claude\n---\n")
    http, _headers = make_client(layout)

    with_query = http.post(f"{PATH}?token={TOKEN}", json={"name": "reviewer"})
    without = http.post(PATH, json={"name": "reviewer"})

    assert with_query.status_code == 401
    assert without.status_code == 401
    assert not snapshots_dir(layout).exists()


def test_an_unwritable_cache_is_a_server_error_envelope(client: TestClient, workspace: WorkspaceLayout) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\n---\n")
    workspace.cache_dir.mkdir(parents=True, exist_ok=True)
    (workspace.cache_dir / "loadouts").write_text("a file where the folder belongs", encoding="utf-8")

    response = client.post(PATH, json={"name": "reviewer"})

    assert response.status_code == 500
    assert response.json()["error"]["reason"] == "io"
    assert stat.S_ISREG((workspace.cache_dir / "loadouts").stat().st_mode)
