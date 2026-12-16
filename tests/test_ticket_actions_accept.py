# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: the `accept` ticket action (triage -> todo) on /api/tickets/{id}/action."""

from __future__ import annotations

from pathlib import Path

import pytest
from grain_contracts.verification import State

from assay.store.db import init_db, insert_ticket
from tests.test_tickets_api import _setup


def _seed(tmp_path: Path, state: State) -> str:
    db = tmp_path / "store.db"
    init_db(db)
    return insert_ticket(title="Agent-filed finding", severity="warning", state=state, db_path=db)


def test_accept_moves_triage_to_todo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _setup(tmp_path, monkeypatch)
    ticket_id = _seed(tmp_path, State.TRIAGE)
    r = client.post(f"/api/tickets/{ticket_id}/action", json={"action": "accept"})
    assert r.status_code == 200
    assert r.json() == {"id": ticket_id, "state": "todo"}


def test_accept_from_todo_is_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _setup(tmp_path, monkeypatch)
    ticket_id = _seed(tmp_path, State.TODO)
    r = client.post(f"/api/tickets/{ticket_id}/action", json={"action": "accept"})
    assert r.status_code == 400


def test_unknown_action_message_lists_accept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _setup(tmp_path, monkeypatch)
    ticket_id = _seed(tmp_path, State.TRIAGE)
    r = client.post(f"/api/tickets/{ticket_id}/action", json={"action": "bogus"})
    assert r.status_code == 422
    assert "accept" in r.text
