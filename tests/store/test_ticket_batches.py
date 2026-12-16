# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""CP-008 batches: many tickets per Grain task; a failed or reopened ticket splits out."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from grain_contracts.verification import State

from assay._vendor.warden import WardenConfig, issue_token
from assay.auth.admin import hash_password
from assay.ingest.app import app
from assay.keys.store import create_key
from assay.store.db import (
    StoreError,
    get_ticket,
    init_db,
    insert_ticket,
    is_batched,
    split_ticket_out,
    tickets_sharing_task,
)

app_module = importlib.import_module("assay.ingest.app")

_SECRET = "x" * 32
_EMAIL = "admin@test.com"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, str, Path]:
    monkeypatch.setenv("ASSAY_ADMIN_EMAIL", _EMAIL)
    monkeypatch.setenv("ASSAY_ADMIN_PASSWORD_HASH", hash_password("pw"))
    monkeypatch.setenv("WARDEN_SECRET", _SECRET)
    key = create_key(str(tmp_path / "keys.json"))
    app.state.key_store = str(tmp_path / "keys.json")
    app.state.store_db = str(tmp_path / "s.db")
    app.state.output_dir = str(tmp_path / "out")
    db = tmp_path / "s.db"
    init_db(db)
    tc = TestClient(app, follow_redirects=False)
    tc.cookies.set("warden_session", issue_token(_EMAIL, WardenConfig(secret=_SECRET)))
    return tc, key, db


def _two(db: Path, state: State) -> tuple[str, str]:
    a = insert_ticket("a", "warning", state=state, grain_task_id="TASK-0500", db_path=db)
    b = insert_ticket("b", "warning", state=state, grain_task_id="TASK-0500", db_path=db)
    return a, b


def _verdict(tc: TestClient, key: str, ticket_id: str, outcome: str) -> None:
    original = app_module.format_sdk_packet

    def fake(payload: object, verification_id: str | None = None) -> dict[str, object]:
        packet = original(payload, verification_id=verification_id)
        packet["outcome"] = outcome
        return packet

    mp = pytest.MonkeyPatch()
    mp.setattr(app_module, "format_sdk_packet", fake)
    try:
        r = tc.post(
            "/ingest",
            json={
                "captured_at": "2026-07-07T00:00:00Z",
                "url": "https://x.test",
                "viewport": {"width": 800, "height": 600},
                "user_agent": "UA",
                "screenshot": "aGVsbG8=",
                "user_comment": None,
                "metadata": {},
                "kind": "verification",
                "source_ticket_id": ticket_id,
            },
            headers={"X-Assay-Key": key},
        )
    finally:
        mp.undo()
    assert r.status_code == 200


def test_two_tickets_can_share_a_task(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    init_db(db)
    a, b = _two(db, State.IN_PROGRESS)
    assert sorted(tickets_sharing_task("TASK-0500", db)) == sorted([a, b])
    ticket = get_ticket(a, db)
    assert ticket is not None and is_batched(ticket, db)


def test_failed_verdict_splits_batched_ticket_out(client: tuple[TestClient, str, Path]) -> None:
    tc, key, db = client
    a, b = _two(db, State.IN_PROGRESS)
    _verdict(tc, key, a, "fail")
    first, second = get_ticket(a, db), get_ticket(b, db)
    assert first is not None and second is not None
    assert first["state"] == "todo" and first["grain_task_id"] is None
    assert second["state"] == "in_progress" and second["grain_task_id"] == "TASK-0500"


def test_failed_verdict_alone_keeps_in_progress(client: tuple[TestClient, str, Path]) -> None:
    tc, key, db = client
    a = insert_ticket("a", "warning", state=State.IN_PROGRESS, grain_task_id="TASK-0501", db_path=db)
    _verdict(tc, key, a, "fail")
    t = get_ticket(a, db)
    assert t is not None
    assert t["state"] == "in_progress" and t["grain_task_id"] == "TASK-0501"


def test_reopen_batched_done_ticket_splits_out(client: tuple[TestClient, str, Path]) -> None:
    tc, _key, db = client
    a, b = _two(db, State.DONE)
    r = tc.post(f"/api/tickets/{a}/action", json={"action": "reopen"})
    assert r.status_code == 200
    assert r.json() == {"id": a, "state": "todo"}
    first, second = get_ticket(a, db), get_ticket(b, db)
    assert first is not None and second is not None
    assert first["grain_task_id"] is None
    assert second["state"] == "done" and second["grain_task_id"] == "TASK-0500"


def test_reopen_alone_keeps_task(client: tuple[TestClient, str, Path]) -> None:
    tc, _key, db = client
    a = insert_ticket("a", "warning", state=State.DONE, grain_task_id="TASK-0502", db_path=db)
    r = tc.post(f"/api/tickets/{a}/action", json={"action": "reopen"})
    assert r.status_code == 200
    assert r.json() == {"id": a, "state": "in_progress"}
    t = get_ticket(a, db)
    assert t is not None and t["grain_task_id"] == "TASK-0502"


def test_split_ticket_out_from_triage_raises(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    init_db(db)
    a = insert_ticket("a", "warning", state=State.TRIAGE, db_path=db)
    with pytest.raises(StoreError):
        split_ticket_out(a, db)
