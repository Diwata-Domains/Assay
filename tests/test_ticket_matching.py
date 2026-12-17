# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: building the match query and ranking candidate tickets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from assay.store import db
from assay.tickets.matching import find_candidates, query_tokens

URL = "https://assay.example"


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    path = tmp_path / "s.db"
    db.init_db(path)
    return path


def _find(store: Path, *texts: str, boost: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
    return find_candidates(list(texts), boost_project_id=boost, db_path=store, public_url=URL, limit=limit)


def test_query_tokens_rules() -> None:
    assert query_tokens("The SAVE button, on the Settings page!", "save it now") == [
        "save",
        "button",
        "settings",
        "page",
        "now",
    ]
    many = " ".join(f"word{i}" for i in range(50))
    assert len(query_tokens(many)) == 32


def test_search_survives_fts_syntax(store: Path) -> None:
    tid = db.insert_ticket("Quote handling", "error", db_path=store)
    out = _find(store, 'quote "handling" NEAR(a b) -x* col:val AND OR NOT ^')
    assert [c["id"] for c in out] == [tid]


def test_search_with_no_usable_words(store: Path) -> None:
    db.insert_ticket("Anything", "error", db_path=store)
    assert _find(store, "it is on a an the", "?? !!") == []


def test_comment_only_match_found(store: Path) -> None:
    tid = db.insert_ticket("Settings misbehave", "error", db_path=store)
    db.insert_ticket_comment(tid, "codex", "the avatar upload spins forever", store)
    (c,) = _find(store, "avatar upload spinning")
    assert c["id"] == tid
    assert c["matched_in"] == "comment"
    assert "[avatar]" in c["snippet"]
    assert len(c["snippet"]) <= 200


def test_stemming_matches(store: Path) -> None:
    tid = db.insert_ticket("crash on save", "error", db_path=store)
    assert [c["id"] for c in _find(store, "it crashes")] == [tid]


def test_cross_project_match_has_project_name(store: Path) -> None:
    conclave = db.insert_project("conclave", db_path=store)
    tid = db.insert_ticket("Invite link expired", "error", project_id=conclave, db_path=store)
    db.insert_ticket_comment(tid, "codex", "x", store)
    (c,) = _find(store, "invite link")
    assert c == {
        "id": tid,
        "title": "Invite link expired",
        "project": "conclave",
        "state": "triage",
        "sightings": 1,
        "score": 1.0,
        "matched_in": "title",
        "snippet": c["snippet"],
        "url": f"{URL}/dashboard/tickets/{tid}",
    }


def test_title_match_outranks_comment_match(store: Path) -> None:
    by_comment = db.insert_ticket("Unrelated", "error", db_path=store)
    db.insert_ticket_comment(by_comment, "codex", "export to csv hangs", store)
    by_title = db.insert_ticket("CSV export hangs", "error", db_path=store)
    out = _find(store, "csv export hangs")
    assert [c["id"] for c in out] == [by_title, by_comment]
    assert out[0]["score"] == 1.0
    assert 0.2 <= out[1]["score"] < 1.0


def test_app_boost_breaks_tie(store: Path) -> None:
    apex = db.insert_project("apex", db_path=store)
    grain = db.insert_project("grain", db_path=store)
    in_grain = db.insert_ticket("Sidebar flickers", "error", project_id=grain, db_path=store)
    in_apex = db.insert_ticket("Sidebar flickers", "error", project_id=apex, db_path=store)
    assert _find(store, "sidebar flickers", boost=apex)[0]["id"] == in_apex
    assert _find(store, "sidebar flickers", boost=grain)[0]["id"] == in_grain


def test_limit_and_relative_score(store: Path) -> None:
    for i in range(8):
        db.insert_ticket(f"Toast message {i}", "info", db_path=store)
    out = _find(store, "toast message")
    assert len(out) == 5
    assert out[0]["score"] == 1.0
    assert all(0.2 <= c["score"] <= 1.0 for c in out)
    assert len(_find(store, "toast", limit=2)) == 2


def test_weak_matches_dropped(store: Path) -> None:
    strong = db.insert_ticket("Payment webhook retries forever", "error", db_path=store)
    weak = db.insert_ticket("Other", "error", db_path=store)
    db.insert_ticket_comment(weak, "codex", ("filler words " * 200) + "webhook", store)
    ids = [c["id"] for c in _find(store, "payment webhook retries forever")]
    assert ids[0] == strong
    assert weak not in ids


def test_non_ascii_report_matches(store: Path) -> None:
    tid = db.insert_ticket("Café menu shows wrong prices", "error", db_path=store)
    assert [c["id"] for c in _find(store, "the café menu")] == [tid]
    assert [c["id"] for c in _find(store, "cafe MENU")] == [tid]
    assert query_tokens("Naïve Über-Résumé") == ["naive", "uber", "resume"]
