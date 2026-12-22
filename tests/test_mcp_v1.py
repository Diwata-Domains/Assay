# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: the /mcp/v1 streamable-HTTP MCP server (stateless, JSON responses)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assay.contracts.manifest import TOOLS
from assay.ingest.app import app
from assay.keys.store import create_key
from assay.store import db
from assay.tickets.tools import TICKET_TOOLS


@pytest.fixture()
def env(tmp_path: Path) -> dict[str, str]:
    key_store = tmp_path / "keys.json"
    store_db = tmp_path / "store.db"
    db.init_db(store_db)
    pid = db.insert_project("Alpha", db_path=store_db)
    app.state.key_store = str(key_store)
    app.state.store_db = str(store_db)
    app.state.output_dir = str(tmp_path / "out")
    return {
        "client": create_key(str(key_store), label="claude-code", kind="client"),
        "app": create_key(str(key_store), label="alpha-app", project_id=pid),
    }


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(app, follow_redirects=False) as c:
        yield c


def _rpc(client: TestClient, method: str, params: dict[str, Any], key: str | None) -> Any:
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if key is not None:
        headers["X-Assay-Key"] = key
    return client.post("/mcp/v1", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers=headers)


def _call(client: TestClient, key: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    resp = _rpc(client, "tools/call", {"name": name, "arguments": args}, key)
    assert resp.status_code == 200, resp.text
    result: dict[str, Any] = resp.json()["result"]
    return result


def test_mcp_v1_requires_key(env: dict[str, str], client: TestClient) -> None:
    missing = _rpc(client, "tools/list", {}, None)
    assert missing.status_code == 401
    assert "detail" in missing.json()
    bad = _rpc(client, "tools/list", {}, "wrong")
    assert bad.status_code == 401
    assert "detail" in bad.json()


def test_mcp_v1_subpath_requires_key(env: dict[str, str], client: TestClient) -> None:
    resp = client.post("/mcp/v1/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert resp.status_code == 401


def test_mcp_v1_no_trailing_slash(env: dict[str, str], client: TestClient) -> None:
    resp = _rpc(client, "tools/list", {}, env["client"])
    assert resp.status_code == 200
    body = resp.json()
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == 1
    assert "result" in body


def test_client_key_lists_14_tools(env: dict[str, str], client: TestClient) -> None:
    resp = _rpc(client, "tools/list", {}, env["client"])
    names = {t["name"] for t in resp.json()["result"]["tools"]}
    expected = {t["name"] for t in TOOLS} | {t["name"] for t in TICKET_TOOLS}
    assert len(expected) == 14
    assert names == expected


def test_report_issue_over_mcp_round_trip(env: dict[str, str], client: TestClient) -> None:
    filed = _call(client, env["client"], "file_ticket", {"title": "Login button broken", "project": "Alpha"})
    ticket_id = filed["structuredContent"]["id"]
    found = _call(client, env["client"], "report_issue", {"report": "the login button is broken again"})
    assert found["isError"] is False
    assert [c["id"] for c in found["structuredContent"]["candidates"]] == [ticket_id]
    added = _call(client, env["client"], "report_issue", {"report": "again", "append_to": ticket_id})
    assert added["structuredContent"]["sightings"] == 2


def test_file_ticket_over_mcp_round_trip(env: dict[str, str], client: TestClient) -> None:
    filed = _call(client, env["client"], "file_ticket", {"title": "Login button broken", "project": "Alpha"})
    assert filed["isError"] is False
    ticket_id = filed["structuredContent"]["id"]
    assert filed["content"][0]["type"] == "text"
    assert ticket_id in filed["content"][0]["text"]

    got = _call(client, env["client"], "get_ticket", {"ticket_id": ticket_id})
    assert got["isError"] is False
    assert got["structuredContent"]["reporter"] == "claude-code"


def test_app_key_cannot_call_ticket_tools(env: dict[str, str], client: TestClient) -> None:
    result = _call(client, env["app"], "list_projects", {})
    assert result["isError"] is True
    assert "client key" in result["content"][0]["text"]


def test_verification_tool_over_mcp_v1(env: dict[str, str], client: TestClient) -> None:
    result = _call(client, env["client"], "list_runs", {})
    assert result["isError"] is False
    assert result["structuredContent"] == {"runs": []}


def test_verification_tool_error_is_tool_error(env: dict[str, str], client: TestClient) -> None:
    result = _call(client, env["client"], "get_report", {})
    assert result["isError"] is True
    assert "verification_id" in result["content"][0]["text"]


def test_unknown_tool_is_tool_error(env: dict[str, str], client: TestClient) -> None:
    result = _call(client, env["client"], "nope", {})
    assert result["isError"] is True


def test_second_lifespan_still_serves(env: dict[str, str]) -> None:
    for _ in range(2):
        with TestClient(app) as c:
            assert _rpc(c, "tools/list", {}, env["client"]).status_code == 200


def test_mcp_v1_get_with_valid_key_is_405(env: dict[str, str], client: TestClient) -> None:
    resp = client.get("/mcp/v1", headers={"X-Assay-Key": env["client"], "Accept": "text/event-stream"})
    assert resp.status_code == 405
    assert resp.headers["allow"] == "POST"
    assert resp.json() == {"detail": "method not allowed"}


def test_mcp_v1_delete_with_valid_key_is_405(env: dict[str, str], client: TestClient) -> None:
    resp = client.delete("/mcp/v1", headers={"X-Assay-Key": env["client"]})
    assert resp.status_code == 405
    assert resp.headers["allow"] == "POST"


def test_mcp_v1_get_without_key_is_401(env: dict[str, str], client: TestClient) -> None:
    assert client.get("/mcp/v1").status_code == 401
