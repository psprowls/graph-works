"""`GET /v1/loadouts` delegates to the kernel adapter and projects through gw-wire."""

from __future__ import annotations

from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadouts import run_loadout_list
from gw_wire.loadout import loadout_list_payload
from starlette.testclient import TestClient


def _write(workspace: WorkspaceLayout, filename: str, text: str) -> None:
    folder = workspace.root / "loadouts"
    folder.mkdir(exist_ok=True)
    (folder / filename).write_text(text, encoding="utf-8", newline="\n")


def test_the_route_returns_the_wire_projection_of_the_kernel_listing(
    client: TestClient, workspace: WorkspaceLayout
) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nlabel: Reviewer\nicon: eye\ncolor: blue\n---\n")

    response = client.get("/v1/loadouts")

    assert response.status_code == 200
    assert response.json() == loadout_list_payload(run_loadout_list(workspace))
    assert response.json()["loadouts"][0]["name"] == "reviewer"


def test_an_edit_shows_on_the_next_call_and_errors_carry_findings(
    client: TestClient, workspace: WorkspaceLayout
) -> None:
    _write(workspace, "broken.md", "---\nmodel: x\n---\n")
    first = client.get("/v1/loadouts").json()
    assert first["loadouts"][0]["findings"]

    _write(workspace, "broken.md", "---\nagent: codex\n---\n")
    second = client.get("/v1/loadouts").json()

    assert not second["loadouts"][0]["findings"]


def test_no_loadouts_folder_is_an_empty_listing(client: TestClient) -> None:
    response = client.get("/v1/loadouts")

    assert response.status_code == 200
    assert response.json() == {"loadouts": [], "findings": []}
