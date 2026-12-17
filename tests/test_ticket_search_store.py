# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: ticket sightings, the full-text index and appended sightings in the store."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from grain_contracts.verification import State

from assay.store import db
from assay.store.db import StoreError


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    path = tmp_path / "s.db"
    db.init_db(path)
    return path


def _hits(match: str, store: Path) -> list[tuple[str, str]]:
    return [(str(r["ticket_id"]), str(r["kind"])) for r in db.search_ticket_text(match, db_path=store)]


def test_new_ticket_has_one_sighting(store: Path) -> None:
    tid = db.insert_ticket("Save fails", "error", db_path=store)
    t = db.get_ticket(tid, store)
    assert t is not None
    assert t["sightings"] == 1


def test_title_description_and_comment_rows_indexed(store: Path) -> None:
    tid = db.insert_ticket("Settings page", "error", description="the toggle is grey", db_path=store)
    db.insert_ticket_comment(tid, "codex", "it crashes after saving", store)
    assert _hits('"settings"', store) == [(tid, "title")]
    assert _hits('"toggle"', store) == [(tid, "description")]
    # porter stemming: "crash" matches "crashes"
    assert _hits('"crash"', store) == [(tid, "comment")]
    row = db.search_ticket_text('"crash"', db_path=store)[0]
    assert isinstance(row["rank"], float)
    assert "crashes" in str(row["snippet"])


def test_closed_tickets_not_returned(store: Path) -> None:
    done = db.insert_ticket("Export broken", "error", state=State.DONE, db_path=store)
    canceled = db.insert_ticket("Export broken again", "error", state=State.CANCELED, db_path=store)
    live = db.insert_ticket("Export still broken", "error", db_path=store)
    ids = {t for t, _ in _hits('"export"', store)}
    assert ids == {live}
    assert done not in ids and canceled not in ids


def test_title_weighted_above_comment(store: Path) -> None:
    by_title = db.insert_ticket("Upload stalls", "error", db_path=store)
    by_comment = db.insert_ticket("Other thing", "error", db_path=store)
    db.insert_ticket_comment(by_comment, "codex", "upload stalls here too", store)
    rows = db.search_ticket_text('"upload" OR "stalls"', db_path=store)
    best = {}
    for r in rows:
        best[r["ticket_id"]] = min(best.get(r["ticket_id"], 0.0), float(r["rank"]))
    assert best[by_title] < best[by_comment]


def test_backfill_on_init_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db.init_db(path)
    tid = db.insert_ticket("Legacy crash on boot", "error", db_path=path)
    db.insert_ticket_comment(tid, "codex", "seen on monday", path)
    with sqlite3.connect(path) as conn:  # simulate a store from before the index existed
        conn.execute("DROP TABLE ticket_search")
        for trig in ("ticket_search_ai", "ticket_search_au", "ticket_comment_search_ai"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
    db.init_db(path)
    db.init_db(path)
    assert _hits('"legacy"', path) == [(tid, "title")]
    assert _hits('"monday"', path) == [(tid, "comment")]


def test_title_update_reindexed(store: Path) -> None:
    tid = db.insert_ticket("Old words", "error", db_path=store)
    with sqlite3.connect(store) as conn:
        conn.execute("UPDATE tickets SET title = 'Fresh words' WHERE id = ?", (tid,))
    assert _hits('"old"', store) == []
    assert _hits('"fresh"', store) == [(tid, "title")]


def test_append_sighting_increments_and_comments(store: Path) -> None:
    tid = db.insert_ticket("Save fails", "error", db_path=store)
    comment_id, sightings = db.append_sighting(tid, "claude-code", "again on settings", db_path=store)
    assert sightings == 2
    comments = db.list_ticket_comments(tid, store)
    assert [(c["id"], c["author"], c["body"]) for c in comments] == [(comment_id, "claude-code", "again on settings")]
    _, sightings = db.append_sighting(tid, "claude-code", "and again", db_path=store)
    assert sightings == 3
    t = db.get_ticket(tid, store)
    assert t is not None and t["sightings"] == 3 and t["state"] == "triage"


def test_append_sighting_refuses_closed_and_unknown(store: Path) -> None:
    done = db.insert_ticket("Gone", "error", state=State.DONE, db_path=store)
    with pytest.raises(StoreError, match="is done"):
        db.append_sighting(done, "claude-code", "x", db_path=store)
    with pytest.raises(StoreError, match="not found"):
        db.append_sighting("ASSAY-999", "claude-code", "x", db_path=store)
    assert db.list_ticket_comments(done, store) == []
