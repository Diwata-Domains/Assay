from __future__ import annotations

import base64
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from assay.ingest.app import app
from assay.keys.store import create_key
from assay.store import db as store
from assay.store.db import StoreError


def _db(tmp_path: Path) -> Path:
    db = tmp_path / "s.db"
    store.init_db(db)
    return db


def test_new_ticket_fields_round_trip(tmp_path: Path) -> None:
    db = _db(tmp_path)
    tid = store.insert_ticket(
        "Login 500",
        "error",
        description="steps",
        reporter="claude-code",
        source={"repo": "Diwata-Labs", "path": "apps/apex/x.ts"},
        labels=["bug"],
        db_path=db,
    )
    t = store.get_ticket(tid, db)
    assert t is not None
    assert (t["description"], t["reporter"], t["labels"]) == ("steps", "claude-code", ["bug"])
    assert t["source"] == {"repo": "Diwata-Labs", "path": "apps/apex/x.ts"}


def test_defaults_decode_empty(tmp_path: Path) -> None:
    db = _db(tmp_path)
    tid = store.insert_ticket("t", "info", db_path=db)
    t = store.get_ticket(tid, db)
    assert t is not None
    assert (t["description"], t["reporter"], t["source"], t["labels"]) == ("", "legacy", {}, [])


def test_existing_rows_backfill_reporter_legacy(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE tickets (id TEXT PRIMARY KEY, title TEXT NOT NULL, severity TEXT NOT NULL,"
        " priority TEXT NOT NULL, state TEXT NOT NULL, grain_task_id TEXT, parent_id TEXT,"
        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO tickets VALUES ('ASSAY-1','old','info','none','triage',NULL,NULL,'x','x')"
    )
    conn.commit()
    conn.close()
    store.init_db(db)
    t = store.get_ticket("ASSAY-1", db)
    assert t is not None
    assert t["reporter"] == "legacy"
    assert t["labels"] == []
    assert t["description"] == ""


def test_search_filters(tmp_path: Path) -> None:
    db = _db(tmp_path)
    a = store.insert_ticket(
        "Login Broken", "error", reporter="claude-code", labels=["bug"], project_id="p1", db_path=db
    )
    b = store.insert_ticket(
        "Docs typo", "info", description="the LOGIN page", reporter="codex", labels=["docs"],
        project_id="p2", state="todo", db_path=db,
    )
    c = store.insert_ticket("Other", "info", reporter="codex", labels=["bug", "docs"], db_path=db)

    def ids(**kw: object) -> list[str]:
        return [str(t["id"]) for t in store.search_tickets(db_path=db, **kw)]

    assert ids() == [c, b, a]
    assert ids(project_id="p1") == [a]
    assert ids(state="todo") == [b]
    assert ids(label="bug") == [c, a]
    assert ids(reporter="codex") == [c, b]
    assert sorted(ids(text="login")) == sorted([a, b])
    assert ids(limit=1) == [c]
    assert ids(label="docs", reporter="codex", text="typo") == [b]


def test_update_ticket_fields_never_changes_state(tmp_path: Path) -> None:
    db = _db(tmp_path)
    tid = store.insert_ticket("t", "info", db_path=db)
    store.set_ticket_grain_task_id(tid, "TASK-1", db)
    store.update_ticket_fields(tid, priority="high", severity="error", labels=["x"], db_path=db)
    t = store.get_ticket(tid, db)
    assert t is not None
    assert (t["priority"], t["severity"], t["labels"]) == ("high", "error", ["x"])
    assert t["state"] == "triage"
    assert t["grain_task_id"] == "TASK-1"
    store.update_ticket_fields(tid, priority="low", db_path=db)
    t = store.get_ticket(tid, db)
    assert t is not None
    assert (t["priority"], t["severity"], t["labels"]) == ("low", "error", ["x"])
    with pytest.raises(StoreError):
        store.update_ticket_fields("ASSAY-99", priority="low", db_path=db)
    with pytest.raises(StoreError):
        store.update_ticket_fields(tid, priority="bogus", db_path=db)


def test_comments_round_trip_and_unknown_ticket_raises(tmp_path: Path) -> None:
    db = _db(tmp_path)
    tid = store.insert_ticket("t", "info", db_path=db)
    c1 = store.insert_ticket_comment(tid, "claude-code", "first", db)
    c2 = store.insert_ticket_comment(tid, "codex", "second", db)
    assert c2 > c1
    comments = store.list_ticket_comments(tid, db)
    assert [c["body"] for c in comments] == ["first", "second"]
    assert set(comments[0]) == {"id", "ticket_id", "author", "body", "created_at"}
    assert comments[0]["author"] == "claude-code"
    with pytest.raises(StoreError):
        store.insert_ticket_comment("ASSAY-99", "a", "b", db)


def test_count_by_reporter_since(tmp_path: Path) -> None:
    db = _db(tmp_path)
    store.insert_ticket("a", "info", reporter="claude-code", db_path=db)
    store.insert_ticket("b", "info", reporter="claude-code", db_path=db)
    store.insert_ticket("c", "info", reporter="codex", db_path=db)
    assert store.count_tickets_by_reporter_since("claude-code", "2000-01-01T00:00:00Z", db) == 2
    assert store.count_tickets_by_reporter_since("claude-code", "2999-01-01T00:00:00Z", db) == 0
    assert store.count_tickets_by_reporter_since("nobody", "2000-01-01T00:00:00Z", db) == 0


def test_ingest_report_ticket_reporter_is_sdk_project(tmp_path: Path) -> None:
    keys = str(tmp_path / "keys.json")
    app.state.key_store = keys
    app.state.store_db = str(tmp_path / "store.db")
    app.state.output_dir = str(tmp_path / "output")
    key = create_key(keys, label="crm", project_id="proj-crm")
    payload = {
        "captured_at": "2026-07-23T10:00:00Z",
        "url": "https://crm.example/dashboard",
        "viewport": {"width": 1440, "height": 900},
        "user_agent": "Mozilla/5.0",
        "screenshot": base64.b64encode(b"fake-png-data").decode(),
        "user_comment": "label truncated",
        "metadata": {},
        "kind": "report",
    }
    r = TestClient(app).post("/ingest", json=payload, headers={"X-Assay-Key": key})
    assert r.status_code == 200
    tickets = store.list_tickets(db_path=Path(app.state.store_db))
    assert len(tickets) == 1
    assert tickets[0]["reporter"] == "sdk:proj-crm"


def test_bogus_severity_rejected(tmp_path: Path) -> None:
    db = _db(tmp_path)
    with pytest.raises(StoreError):
        store.insert_ticket("t", "bogus", db_path=db)
    tid = store.insert_ticket("t", "warning", db_path=db)
    with pytest.raises(StoreError):
        store.update_ticket_fields(tid, severity="bogus", db_path=db)
    t = store.get_ticket(tid, db)
    assert t is not None
    assert t["severity"] == "warning"
