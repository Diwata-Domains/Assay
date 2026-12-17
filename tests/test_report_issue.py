# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: report_issue — search, then append to a match or file a new ticket."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from grain_contracts.verification import State

from assay.keys.store import KeyMatch
from assay.store import db
from assay.tickets.tools import TICKET_TOOLS, TicketToolError, call_ticket_tool

URL = "https://assay.example"


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    path = tmp_path / "s.db"
    db.init_db(path)
    return path


def _caller(label: str = "claude-code", limit: int = 50) -> KeyMatch:
    return KeyMatch("k1", None, label=label, kind="client", daily_ticket_limit=limit)


def _report(store: Path, caller: KeyMatch | None = None, **args: Any) -> dict[str, Any]:
    return call_ticket_tool("report_issue", caller or _caller(), args, db_path=store, public_url=URL)


def _counts(store: Path) -> tuple[int, int]:
    tickets = db.search_tickets(limit=1000, db_path=store)
    comments = sum(len(db.list_ticket_comments(str(t["id"]), store)) for t in tickets)
    return len(tickets), comments


def test_report_issue_listed_in_ticket_tools() -> None:
    (spec,) = [t for t in TICKET_TOOLS if t["name"] == "report_issue"]
    props = spec["input_schema"]["properties"]
    assert spec["input_schema"]["required"] == ["report"]
    assert set(props) >= {"report", "title", "search_terms", "context", "append_to", "file_new"}
    assert set(props["context"]["properties"]) == {"app", "url", "page", "session", "commit"}
    assert "append_to" in spec["description"] and "yes" in spec["description"]


def test_search_mode_writes_nothing(store: Path) -> None:
    conclave = db.insert_project("conclave", db_path=store)
    tid = db.insert_ticket("Settings save does nothing", "error", project_id=conclave, db_path=store)
    db.insert_ticket_comment(tid, "codex", "first seen", store)
    before = _counts(store)
    out = _report(store, report="The save button on settings does nothing", context={"app": "apex"})
    assert _counts(store) == before
    assert out["mode"] == "search"
    assert [c["id"] for c in out["candidates"]] == [tid]
    assert out["candidates"][0]["project"] == "conclave"
    assert "append_to" in out["next"] and "file_new" in out["next"]


def test_search_mode_with_no_match_says_file_new(store: Path) -> None:
    out = _report(store, report="Totally novel problem")
    assert out == {"mode": "search", "candidates": [], "next": out["next"]}
    assert "file_new" in out["next"]


def test_search_terms_find_wording_mismatch(store: Path) -> None:
    tid = db.insert_ticket("Login fails with 500", "error", db_path=store)
    assert _report(store, report="I can't get in")["candidates"] == []
    out = _report(store, report="I can't get in", search_terms=["login", "sign in", "auth"])
    assert [c["id"] for c in out["candidates"]] == [tid]


def test_append_mode(store: Path) -> None:
    conclave = db.insert_project("conclave", db_path=store)
    tid = db.insert_ticket("Settings save does nothing", "error", project_id=conclave, db_path=store)
    out = _report(
        store,
        report="Still broken after reload",
        append_to=tid,
        file_new=False,
        context={"app": "conclave", "url": "https://conclave.example/settings"},
    )
    assert out["mode"] == "appended"
    assert out["ticket_id"] == tid
    assert out["sightings"] == 2
    assert out["project"] == "conclave"
    assert out["url"] == f"{URL}/dashboard/tickets/{tid}"
    (comment,) = db.list_ticket_comments(tid, store)
    assert comment["id"] == out["comment_id"]
    assert comment["author"] == "claude-code"
    assert comment["body"] == (
        "Reported again (sighting 2) by claude-code · app conclave · https://conclave.example/settings"
        "\n\nStill broken after reload"
    )
    t = db.get_ticket(tid, store)
    assert t is not None and t["state"] == "triage" and t["sightings"] == 2


def test_append_header_uses_page_without_url(store: Path) -> None:
    tid = db.insert_ticket("Graph empty", "error", db_path=store)
    _report(store, report="empty again", append_to=tid, context={"page": "Dashboard"})
    (comment,) = db.list_ticket_comments(tid, store)
    assert comment["body"] == "Reported again (sighting 2) by claude-code · Dashboard\n\nempty again"


def test_append_refuses_closed_unknown_and_both_flags(store: Path) -> None:
    done = db.insert_ticket("Gone", "error", state=State.DONE, db_path=store)
    with pytest.raises(TicketToolError, match="file_new"):
        _report(store, report="x", append_to=done)
    with pytest.raises(TicketToolError, match="not found"):
        _report(store, report="x", append_to="ASSAY-999")
    live = db.insert_ticket("Live", "error", db_path=store)
    with pytest.raises(TicketToolError, match="not both"):
        _report(store, report="x", title="x", append_to=live, file_new=True)
    assert db.list_ticket_comments(live, store) == []


def test_append_refuses_oversized_comment(store: Path) -> None:
    tid = db.insert_ticket("Big", "error", db_path=store)
    with pytest.raises(TicketToolError, match="shorten the report or file_new"):
        _report(store, report="x" * 10240, append_to=tid)
    t = db.get_ticket(tid, store)
    assert t is not None and t["sightings"] == 1


def test_file_mode_routes_by_context_app_and_keeps_source(store: Path) -> None:
    conclave = db.insert_project("conclave", db_path=store)
    out = _report(
        store,
        report="Avatar upload spins forever",
        title="Avatar upload spins",
        file_new=True,
        severity="warning",
        labels=["bug"],
        context={"app": "Conclave", "url": "https://c.example/me", "page": "Profile", "session": "s1"},
    )
    assert out["mode"] == "filed"
    assert out["state"] == "triage"
    assert out["sightings"] == 1
    assert out["project"] == "conclave"
    t = db.get_ticket(out["id"], store)
    assert t is not None
    assert t["project_id"] == conclave
    assert t["description"] == "Avatar upload spins forever"
    assert t["reporter"] == "claude-code"
    assert t["labels"] == ["bug"] and t["severity"] == "warning"
    assert t["source"] == {"app": "Conclave", "url": "https://c.example/me", "page": "Profile", "session": "s1"}


def test_file_mode_project_arg_beats_context_app(store: Path) -> None:
    db.insert_project("conclave", db_path=store)
    db.insert_project("apex", db_path=store)
    out = _report(store, report="r", title="t", file_new=True, project="apex", context={"app": "conclave"})
    assert out["project"] == "apex"


def test_file_mode_unknown_app_goes_unassigned(store: Path) -> None:
    out = _report(store, report="r", title="t", file_new=True, context={"app": "nowhere"})
    assert out["project"] is None
    assert "nowhere" in out["next"]


def test_file_mode_requires_title(store: Path) -> None:
    with pytest.raises(TicketToolError, match="title is required"):
        _report(store, report="r", file_new=True)


def test_file_mode_rate_limited(store: Path) -> None:
    caller = _caller(limit=1)
    _report(store, caller, report="r", title="one", file_new=True)
    with pytest.raises(TicketToolError, match="rate limit"):
        _report(store, caller, report="r", title="two", file_new=True)


@pytest.mark.parametrize(
    "bad",
    [
        {"report": ""},
        {"report": "x" * 20481},
        {"report": "r", "search_terms": "login"},
        {"report": "r", "search_terms": ["a"] * 11},
        {"report": "r", "search_terms": ["x" * 101]},
        {"report": "r", "context": "apex"},
        {"report": "r", "context": {"app": 3}},
        {"report": "r", "file_new": "yes"},
        {"report": "r", "title": "x" * 201, "file_new": True},
    ],
)
def test_invalid_arguments_refused(store: Path, bad: dict[str, Any]) -> None:
    with pytest.raises(TicketToolError) as exc:
        _report(store, **bad)
    assert "unknown tool" not in str(exc.value)


def test_context_unknown_keys_ignored(store: Path) -> None:
    out = _report(store, report="r", title="t", file_new=True, context={"app": "x", "evil": "y"})
    t = db.get_ticket(out["id"], store)
    assert t is not None and t["source"] == {"app": "x"}


def test_comment_ticket_does_not_add_sighting(store: Path) -> None:
    tid = db.insert_ticket("Quiet", "error", db_path=store)
    call_ticket_tool("comment_ticket", _caller(), {"ticket_id": tid, "body": "hm"}, db_path=store, public_url=URL)
    t = db.get_ticket(tid, store)
    assert t is not None and t["sightings"] == 1


def test_non_client_refused(store: Path) -> None:
    svc = KeyMatch("k2", None, label="svc", kind="service")
    with pytest.raises(TicketToolError):
        _report(store, svc, report="r")


def test_search_terms_survive_long_report(store: Path) -> None:
    tid = db.insert_ticket("Authentication fails with 500", "error", db_path=store)
    report = " ".join(f"word{i}" for i in range(40))
    out = _report(store, report=report, search_terms=["authentication"])
    assert [c["id"] for c in out["candidates"]] == [tid]
