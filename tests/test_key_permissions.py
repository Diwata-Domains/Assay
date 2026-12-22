# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: what each kind of API key may do, on every surface that accepts a key."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import bcrypt
import pytest
from fastapi.testclient import TestClient

from assay.ingest.app import app
from assay.keys.store import create_key
from assay.store import db

VID = "VERIFY-0089-001"
PAGE = "https://example.com/page"

READ_AND_RUN = {
    "run_verification",
    "code_review",
    "get_report",
    "get_status",
    "list_runs",
    "list_baselines",
}
BASELINE_CHANGES = ["set_baseline", "approve_baseline", "reject_baseline"]
TICKETS = {
    "file_ticket",
    "report_issue",
    "list_tickets",
    "get_ticket",
    "comment_ticket",
    "update_ticket",
    "link_ticket_task",
    "list_projects",
}

APP_KEYS = ["app", "legacy_bound"]
NON_APP_KEYS = ["client", "service", "legacy_unbound"]
ALL_KEYS = APP_KEYS + NON_APP_KEYS

_PACKET: dict[str, object] = {
    "verification_id": VID,
    "task_id": "TASK-0089",
    "issue_type": "test_failure",
    "severity": "info",
    "outcome": "pass",
    "summary": "key permissions test",
    "artifact_refs": [],
    "followup_candidates": [],
    "verified_at": "2026-12-22T10:00:00Z",
    "url": PAGE,
}

_CAPTURE = {
    "captured_at": "2026-12-22T10:00:00Z",
    "url": PAGE,
    "viewport": {"width": 8, "height": 8},
    "user_agent": "pytest",
    "screenshot": "aGVsbG8=",
    "user_comment": "it broke",
    "metadata": {},
    "kind": "report",
}


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    """One store plus key file for the module; cheap bcrypt rounds keep the matrix fast."""
    root = tmp_path_factory.mktemp("seeded")
    store = root / "store.db"
    db.init_db(store)
    db.insert_packet(_PACKET, store)
    pid = db.insert_project("Alpha", db_path=store)
    path = root / "keys.json"
    salt = bcrypt.gensalt(4)
    with patch("assay.keys.store.bcrypt.gensalt", return_value=salt):
        raw = {
            "client": create_key(str(path), label="claude-code", kind="client"),
            "app": create_key(str(path), label="website", project_id=pid),
            "service": create_key(str(path), label="grain", kind="service"),
            "legacy_bound": create_key(str(path), label="old-website", project_id=pid),
            "legacy_unbound": create_key(str(path), label="old-grain"),
        }
    data = json.loads(path.read_text())
    for entry in data["keys"]:
        if entry["label"].startswith("old-"):
            del entry["kind"]
    path.write_text(json.dumps(data))
    return root, raw


@pytest.fixture()
def store_db(seeded: tuple[Path, dict[str, str]], tmp_path: Path) -> Path:
    shutil.copytree(seeded[0], tmp_path, dirs_exist_ok=True)
    return tmp_path / "store.db"


@pytest.fixture()
def keys(seeded: tuple[Path, dict[str, str]], store_db: Path, tmp_path: Path) -> dict[str, str]:
    app.state.key_store = str(tmp_path / "keys.json")
    app.state.store_db = str(store_db)
    app.state.output_dir = str(tmp_path / "out")
    return seeded[1]


@pytest.fixture()
def http(keys: dict[str, str]) -> Iterator[TestClient]:
    with TestClient(app, follow_redirects=False) as c:
        yield c


def _rpc(http: TestClient, key: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    resp = http.post(
        "/mcp/v1",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        headers={"X-Assay-Key": key, "Accept": "application/json, text/event-stream"},
    )
    assert resp.status_code == 200, resp.text
    result: dict[str, Any] = resp.json()["result"]
    return result


def _v1_call(http: TestClient, key: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return _rpc(http, key, "tools/call", {"name": tool, "arguments": args})


def _assert_untouched(store_db: Path) -> None:
    assert db.list_baselines(store_db) == {}
    packet = db.get_packet(VID, store_db)
    assert packet is not None
    assert packet.get("review_status") is None


# --- /mcp/v1 ---


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("client", READ_AND_RUN | TICKETS),
        ("service", READ_AND_RUN),
        ("legacy_unbound", READ_AND_RUN),
        ("app", set()),
        ("legacy_bound", set()),
    ],
)
def test_v1_lists_only_usable_tools(
    http: TestClient, keys: dict[str, str], kind: str, expected: set[str]
) -> None:
    tools = _rpc(http, keys[kind], "tools/list", {})["tools"]
    assert {t["name"] for t in tools} == expected


@pytest.mark.parametrize("tool", BASELINE_CHANGES)
@pytest.mark.parametrize("kind", ALL_KEYS)
def test_v1_refuses_baseline_changes_for_every_key(
    http: TestClient, keys: dict[str, str], store_db: Path, kind: str, tool: str
) -> None:
    result = _v1_call(http, keys[kind], tool, {"verification_id": VID})
    assert result["isError"] is True
    assert "API keys cannot set, approve or reject baselines" in result["content"][0]["text"]
    _assert_untouched(store_db)


@pytest.mark.parametrize("tool", sorted(READ_AND_RUN))
@pytest.mark.parametrize("kind", APP_KEYS)
def test_v1_refuses_verification_tools_for_app_keys(
    http: TestClient, keys: dict[str, str], kind: str, tool: str
) -> None:
    with patch("assay.api.mcp.service") as engine:
        result = _v1_call(http, keys[kind], tool, {"verification_id": VID, "target": PAGE, "diff": "d"})
    assert result["isError"] is True
    assert "app keys can only send reports" in result["content"][0]["text"]
    assert engine.mock_calls == []


@pytest.mark.parametrize("kind", NON_APP_KEYS)
def test_v1_client_and_service_keys_still_read(http: TestClient, keys: dict[str, str], kind: str) -> None:
    result = _v1_call(http, keys[kind], "get_report", {"verification_id": VID})
    assert result["isError"] is False
    assert result["structuredContent"]["verification_id"] == VID


@pytest.mark.parametrize("kind", [k for k in ALL_KEYS if k != "client"])
def test_v1_refuses_ticket_tools_without_a_client_key(
    http: TestClient, keys: dict[str, str], kind: str
) -> None:
    result = _v1_call(http, keys[kind], "list_projects", {})
    assert result["isError"] is True
    assert "client key" in result["content"][0]["text"]


# --- /mcp/tools, /mcp/manifest, /mcp/call ---


@pytest.mark.parametrize("path", ["/mcp/tools", "/mcp/manifest"])
@pytest.mark.parametrize("kind", ALL_KEYS)
def test_http_lists_only_usable_tools(http: TestClient, keys: dict[str, str], kind: str, path: str) -> None:
    resp = http.get(path, headers={"X-Assay-Key": keys[kind]})
    assert resp.status_code == 200
    expected = set() if kind in APP_KEYS else READ_AND_RUN
    assert {t["name"] for t in resp.json()["tools"]} == expected


@pytest.mark.parametrize("tool", BASELINE_CHANGES)
@pytest.mark.parametrize("kind", ALL_KEYS)
def test_call_refuses_baseline_changes_for_every_key(
    http: TestClient, keys: dict[str, str], store_db: Path, kind: str, tool: str
) -> None:
    resp = http.post(
        "/mcp/call",
        headers={"X-Assay-Key": keys[kind]},
        json={"tool": tool, "input": {"verification_id": VID}},
    )
    assert resp.status_code == 403
    assert "API keys cannot set, approve or reject baselines" in resp.json()["detail"]
    _assert_untouched(store_db)


@pytest.mark.parametrize("tool", sorted(READ_AND_RUN))
@pytest.mark.parametrize("kind", APP_KEYS)
def test_call_refuses_verification_tools_for_app_keys(
    http: TestClient, keys: dict[str, str], kind: str, tool: str
) -> None:
    with patch("assay.api.mcp.service") as engine:
        resp = http.post(
            "/mcp/call",
            headers={"X-Assay-Key": keys[kind]},
            json={"tool": tool, "input": {"verification_id": VID, "target": PAGE, "diff": "d"}},
        )
    assert resp.status_code == 403
    assert "app keys can only send reports" in resp.json()["detail"]
    assert engine.mock_calls == []


@pytest.mark.parametrize("kind", NON_APP_KEYS)
def test_call_client_and_service_keys_still_read(http: TestClient, keys: dict[str, str], kind: str) -> None:
    resp = http.post(
        "/mcp/call",
        headers={"X-Assay-Key": keys[kind]},
        json={"tool": "get_report", "input": {"verification_id": VID}},
    )
    assert resp.status_code == 200
    assert resp.json()["result"]["verification_id"] == VID


# --- /baselines ---


@pytest.mark.parametrize("action", ["set", "approve", "reject"])
@pytest.mark.parametrize("kind", ALL_KEYS)
def test_baseline_routes_refuse_every_key(
    http: TestClient, keys: dict[str, str], store_db: Path, kind: str, action: str
) -> None:
    resp = http.post(
        f"/baselines/{action}", headers={"X-Assay-Key": keys[kind]}, json={"verification_id": VID}
    )
    assert resp.status_code == 403
    assert "API keys cannot set, approve or reject baselines" in resp.json()["detail"]
    _assert_untouched(store_db)


@pytest.mark.parametrize("action", ["set", "approve", "reject"])
def test_baseline_routes_without_a_valid_key_are_401(http: TestClient, action: str) -> None:
    body = {"verification_id": VID}
    assert http.post(f"/baselines/{action}", json=body).status_code == 401
    assert http.post(f"/baselines/{action}", json=body, headers={"X-Assay-Key": "no"}).status_code == 401


# --- other key-authed reads, and what a website still needs ---


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/baselines"), ("GET", "/promotions"), ("POST", f"/promotions/{VID}/ack")],
)
def test_app_keys_refused_outside_reporting(
    http: TestClient, keys: dict[str, str], store_db: Path, method: str, path: str
) -> None:
    for kind in APP_KEYS:
        resp = http.request(method, path, headers={"X-Assay-Key": keys[kind]})
        assert resp.status_code == 403
        assert "app keys can only send reports" in resp.json()["detail"]
    packet = db.get_packet(VID, store_db)
    assert packet is not None
    assert packet.get("triage_status") is None


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/baselines"), ("GET", "/promotions"), ("POST", f"/promotions/{VID}/ack")],
)
def test_service_keys_keep_grain_and_baseline_reads(
    http: TestClient, keys: dict[str, str], method: str, path: str
) -> None:
    for kind in ("service", "legacy_unbound"):
        assert http.request(method, path, headers={"X-Assay-Key": keys[kind]}).status_code == 200


@pytest.mark.parametrize("kind", ALL_KEYS)
def test_every_key_can_still_send_a_report_and_ping(
    http: TestClient, keys: dict[str, str], store_db: Path, kind: str
) -> None:
    headers = {"X-Assay-Key": keys[kind]}
    assert http.post("/ping", headers=headers).status_code == 200
    assert http.post("/ingest", headers=headers, json=_CAPTURE).json() == {"status": "accepted"}
    assert len(db.list_tickets(None, store_db)) == 1
