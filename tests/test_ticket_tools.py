# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: the transport-free agent ticket tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from assay.keys.store import KeyMatch
from assay.store import db
from assay.tickets.tools import TICKET_TOOLS, TicketToolError, call_ticket_tool

URL = "https://assay.example"


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    path = tmp_path / "s.db"
    db.init_db(path)
    return path


@pytest.fixture()
def pid(store: Path) -> str:
    return db.insert_project("Alpha", db_path=store)


def _caller(pid: str | None, label: str = "claude-code", limit: int = 50) -> KeyMatch:
    return KeyMatch("k1", pid, label=label, kind="client", daily_ticket_limit=limit)


def _call(name: str, caller: KeyMatch, args: dict[str, Any], store: Path) -> dict[str, Any]:
    return call_ticket_tool(name, caller, args, db_path=store, public_url=URL)


def _file(store: Path, pid: str, **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"title": "Login button broken", "severity": "error"}
    args.update(over)
    return _call("file_ticket", _caller(pid), args, store)


def test_non_client_caller_refused(store: Path, pid: str) -> None:
    svc = KeyMatch("k2", pid, label="svc", kind="service")
    with pytest.raises(TicketToolError):
        _call("list_projects", svc, {}, store)


def test_unknown_tool(store: Path, pid: str) -> None:
    with pytest.raises(TicketToolError):
        _call("nope", _caller(pid), {}, store)


def test_file_ticket_lands_in_triage_with_server_reporter(store: Path, pid: str) -> None:
    out = _file(store, pid)
    assert out["state"] == "triage"
    assert out["project"] == "Alpha"
    assert out["url"] == f"{URL}/dashboard/tickets/{out['id']}"
    t = db.get_ticket(out["id"], store)
    assert t is not None
    assert t["reporter"] == "claude-code"
    assert out["possible_duplicates"] == []


def test_file_ticket_ignores_identity_and_state_args(store: Path, pid: str) -> None:
    out = _file(store, pid, reporter="founder", state="done", grain_task_id="TASK-9")
    t = db.get_ticket(out["id"], store)
    assert t is not None
    assert t["reporter"] == "claude-code"
    assert t["state"] == "triage"
    assert t["grain_task_id"] is None


def test_file_ticket_unknown_project_lists_valid_ones(store: Path, pid: str) -> None:
    with pytest.raises(TicketToolError, match="Alpha"):
        _call("file_ticket", _caller(None), {"title": "t", "project": "Nope"}, store)


def test_file_ticket_project_by_name_case_insensitive(store: Path, pid: str) -> None:
    other = db.insert_project("Beta", db_path=store)
    out = _call("file_ticket", _caller(None), {"title": "t", "project": "beta"}, store)
    t = db.get_ticket(out["id"], store)
    assert t is not None
    assert t["project_id"] == other
    assert out["project"] == "Beta"


def test_bound_key_project_wins_over_project_argument(store: Path, pid: str) -> None:
    """Spec section 2: a key bound to a project files there whatever `project` says."""
    db.insert_project("Beta", db_path=store)
    out = _file(store, pid, project="beta")
    t = db.get_ticket(out["id"], store)
    assert t is not None
    assert t["project_id"] == pid
    assert out["project"] == "Alpha"


def test_file_ticket_size_limits(store: Path, pid: str) -> None:
    with pytest.raises(TicketToolError, match="200"):
        _file(store, pid, title="x" * 201)
    with pytest.raises(TicketToolError, match="20480"):
        _file(store, pid, description="x" * 20481)
    ok = _file(store, pid, description="x" * 20480)
    with pytest.raises(TicketToolError, match="10240"):
        _call("comment_ticket", _caller(pid), {"ticket_id": ok["id"], "body": "x" * 10241}, store)


def test_file_ticket_bad_severity(store: Path, pid: str) -> None:
    with pytest.raises(TicketToolError):
        _file(store, pid, severity="apocalyptic")


def test_rate_limit_refuses_over_daily_limit(store: Path, pid: str) -> None:
    caller = _caller(pid, limit=2)
    for i in range(2):
        _call("file_ticket", caller, {"title": f"t{i}", "severity": "info"}, store)
    with pytest.raises(TicketToolError) as exc:
        _call("file_ticket", caller, {"title": "t3", "severity": "info"}, store)
    assert str(exc.value) == "rate limit: 2 tickets per 24h for key 'claude-code'"


def test_possible_duplicates_returned_but_not_blocking(store: Path, pid: str) -> None:
    first = _file(store, pid)
    second = _file(store, pid, title="Login button is broken")
    assert [d["id"] for d in second["possible_duplicates"]] == [first["id"]]
    assert second["possible_duplicates"][0] == {
        "id": first["id"],
        "title": "Login button broken",
        "state": "triage",
        "project": "Alpha",
    }
    # Duplicate hints span projects (chat-driven issue reporting, CP-009).
    other = db.insert_project("Beta", db_path=store)
    third = _call("file_ticket", _caller(other), {"title": "Login button broken", "severity": "info"}, store)
    assert [d["id"] for d in third["possible_duplicates"]] == [first["id"], second["id"]]
    assert third["possible_duplicates"][0]["project"] == "Alpha"


def test_list_tickets_filters_and_default_limit_20(store: Path, pid: str) -> None:
    for i in range(25):
        _file(store, pid, title=f"distinct ticket number{i}x{i}")
    out = _call("list_tickets", _caller(pid), {}, store)
    assert out["count"] == 20 and len(out["tickets"]) == 20
    row = out["tickets"][0]
    assert set(row) == {"id", "title", "state", "severity", "priority", "project", "labels", "reporter", "updated_at"}
    assert row["project"] == "Alpha"
    assert _call("list_tickets", _caller(pid), {"limit": 500}, store)["count"] == 25
    assert _call("list_tickets", _caller(pid), {"state": "done"}, store)["count"] == 0
    assert _call("list_tickets", _caller(pid), {"project": "Alpha", "reporter": "claude-code"}, store)["count"] == 20
    with pytest.raises(TicketToolError, match="Alpha"):
        _call("list_tickets", _caller(pid), {"project": "Nope"}, store)


def test_get_ticket_includes_comments_and_packets(store: Path, pid: str) -> None:
    tid = _file(store, pid)["id"]
    _call("comment_ticket", _caller(pid), {"ticket_id": tid, "body": "hello"}, store)
    db.insert_packet(
        {
            "verification_id": "v1",
            "task_id": None,
            "issue_type": "report",
            "severity": "",
            "outcome": "pass",
            "summary": "s",
            "artifact_refs": [],
            "followup_candidates": [],
            "verified_at": "2026-07-07T00:00:00Z",
        },
        store,
    )
    db.set_source_ticket_id("v1", tid, store)
    out = _call("get_ticket", _caller(pid), {"ticket_id": tid}, store)
    assert out["project"] == "Alpha"
    assert out["url"] == f"{URL}/dashboard/tickets/{tid}"
    assert [c["body"] for c in out["comments"]] == ["hello"]
    assert out["packets"] == [{"verification_id": "v1", "outcome": "pass"}]
    with pytest.raises(TicketToolError):
        _call("get_ticket", _caller(pid), {"ticket_id": "ASSAY-9999"}, store)


def test_comment_author_is_server_set(store: Path, pid: str) -> None:
    tid = _file(store, pid)["id"]
    out = _call("comment_ticket", _caller(pid), {"ticket_id": tid, "body": "hi", "author": "founder"}, store)
    assert out["ticket_id"] == tid
    comments = db.list_ticket_comments(tid, store)
    assert comments[0]["author"] == "claude-code"


def test_update_ticket_rejects_state_field(store: Path, pid: str) -> None:
    tid = _file(store, pid)["id"]
    with pytest.raises(TicketToolError, match="update_ticket cannot change state"):
        _call("update_ticket", _caller(pid), {"ticket_id": tid, "state": "done"}, store)


def test_update_ticket_changes_fields_only(store: Path, pid: str) -> None:
    tid = _file(store, pid)["id"]
    out = _call(
        "update_ticket",
        _caller(pid),
        {"ticket_id": tid, "priority": "high", "labels": ["a"], "reporter": "x"},
        store,
    )
    assert out["priority"] == "high" and out["labels"] == ["a"]
    assert out["reporter"] == "claude-code"
    with pytest.raises(TicketToolError):
        _call("update_ticket", _caller(pid), {"ticket_id": tid, "priority": "zzz"}, store)


def test_link_ticket_task_requires_todo(store: Path, pid: str) -> None:
    tid = _file(store, pid)["id"]
    with pytest.raises(TicketToolError, match="todo"):
        _call("link_ticket_task", _caller(pid), {"ticket_id": tid, "grain_task_id": "TASK-0001"}, store)


def test_link_ticket_task_moves_todo_to_in_progress_and_allows_shared_task(store: Path, pid: str) -> None:
    a = _file(store, pid)["id"]
    b = _file(store, pid, title="Another unrelated problem")["id"]
    for t in (a, b):
        db.advance_ticket(t, db.State.TODO, store)
    out = _call("link_ticket_task", _caller(pid), {"ticket_id": a, "grain_task_id": "TASK-0042"}, store)
    assert out == {"ticket_id": a, "grain_task_id": "TASK-0042", "state": "in_progress"}
    out2 = _call("link_ticket_task", _caller(pid), {"ticket_id": b, "grain_task_id": "TASK-0042"}, store)
    assert out2["state"] == "in_progress"


def test_link_ticket_task_rejects_bad_task_id(store: Path, pid: str) -> None:
    tid = _file(store, pid)["id"]
    db.advance_ticket(tid, db.State.TODO, store)
    for bad in ("TASK-9", "task-0001", "TASK-0001; x", ""):
        with pytest.raises(TicketToolError):
            _call("link_ticket_task", _caller(pid), {"ticket_id": tid, "grain_task_id": bad}, store)


def test_list_projects(store: Path, pid: str) -> None:
    out = _call("list_projects", _caller(pid), {}, store)
    assert out == {"projects": [{"id": pid, "name": "Alpha"}]}


def test_no_tool_named_close_cancel_or_reopen() -> None:
    assert len(TICKET_TOOLS) == 8
    for tool in TICKET_TOOLS:
        assert not any(w in tool["name"] for w in ("close", "cancel", "reopen", "approve", "merge"))
        assert "additionalProperties" not in tool["input_schema"]


def test_file_ticket_keeps_agent_source_known_keys(store: Path, pid: str) -> None:
    out = _file(store, pid, source={"repo": "r", "line": 7, "url": "u", "evil": "x", "key_id": "k"})
    t = db.get_ticket(out["id"], store)
    assert t is not None
    assert t["source"] == {"repo": "r", "line": 7, "url": "u"}
    assert "key_id" not in t["source"]
    none = db.get_ticket(_file(store, pid, title="Other thing entirely")["id"], store)
    assert none is not None and none["source"] == {}


def test_file_ticket_source_must_be_object(store: Path, pid: str) -> None:
    with pytest.raises(TicketToolError, match="source"):
        _file(store, pid, source="repo")
    with pytest.raises(TicketToolError, match="source"):
        _file(store, pid, source={"repo": 5})
    with pytest.raises(TicketToolError, match="source"):
        _file(store, pid, source={"line": "7"})


def test_file_ticket_source_size_limit(store: Path, pid: str) -> None:
    with pytest.raises(TicketToolError, match="4096"):
        _file(store, pid, source={"path": "x" * 4097})


def test_file_ticket_severity_defaults_to_info(store: Path, pid: str) -> None:
    out = _call("file_ticket", _caller(pid), {"title": "No severity given"}, store)
    t = db.get_ticket(out["id"], store)
    assert t is not None and t["severity"] == "info"


def test_file_ticket_parent_id_links_and_unknown_parent_refused(store: Path, pid: str) -> None:
    parent = _file(store, pid)["id"]
    child = _file(store, pid, title="Child problem here", parent_id=parent)
    t = db.get_ticket(child["id"], store)
    assert t is not None and t["parent_id"] == parent
    with pytest.raises(TicketToolError, match="parent ticket ASSAY-9999 not found"):
        _file(store, pid, parent_id="ASSAY-9999")
