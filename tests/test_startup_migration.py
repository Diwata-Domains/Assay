# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: the server migrates the schema at startup (lifespan), not only via CLI/ingest."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from assay._vendor.warden import WardenConfig, issue_token
from assay.auth.admin import hash_password
from assay.ingest.app import app as ingest_app
from assay.store.db import init_db

_SECRET = "x" * 32
_EMAIL = "admin@test.com"

# The tickets table exactly as the base commit (1b3caf9e) created it: no
# description/reporter/source/labels/project_id columns.
_OLD_TICKETS = """
CREATE TABLE tickets (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, severity TEXT NOT NULL,
    priority TEXT NOT NULL, state TEXT NOT NULL, grain_task_id TEXT,
    parent_id TEXT REFERENCES tickets(id),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
)
"""


def _old_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(_OLD_TICKETS)
    conn.execute(
        "INSERT INTO tickets VALUES ('ASSAY-1','old','error','none','triage',NULL,NULL,"
        "'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ASSAY_ADMIN_EMAIL", _EMAIL)
    monkeypatch.setenv("ASSAY_ADMIN_PASSWORD_HASH", hash_password("pw"))
    monkeypatch.setenv("WARDEN_SECRET", _SECRET)
    ingest_app.state.output_dir = str(tmp_path)
    ingest_app.state.store_db = str(tmp_path / "store.db")
    client = TestClient(ingest_app, follow_redirects=False)
    client.cookies.set("warden_session", issue_token(_EMAIL, WardenConfig(secret=_SECRET)))
    return client


def test_lifespan_migrates_old_schema_before_ticket_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_db(tmp_path / "store.db")
    client = _client(tmp_path, monkeypatch)
    with client:  # runs the lifespan
        listing = client.get("/api/tickets")
        detail = client.get("/api/tickets/ASSAY-1")
    assert listing.status_code == 200
    assert detail.status_code == 200


def test_init_db_is_idempotent_on_migrated_db(tmp_path: Path) -> None:
    _old_db(tmp_path / "store.db")
    init_db(tmp_path / "store.db")
    init_db(tmp_path / "store.db")
    conn = sqlite3.connect(str(tmp_path / "store.db"))
    cols = [r[1] for r in conn.execute("PRAGMA table_info(tickets)")]
    reporter = conn.execute("SELECT reporter FROM tickets").fetchone()[0]
    conn.close()
    assert cols.count("description") == 1
    assert reporter == "legacy"
