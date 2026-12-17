# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Find open tickets that may describe the same problem as a report.

Approach A of the chat-driven issue reporting design: a broad full-text search over
titles, descriptions and comments in every project. The calling agent, not this module,
decides whether a candidate is really the same issue.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any, Optional

from assay.store import db

MAX_TOKENS = 32
MIN_TOKEN_CHARS = 3
MAX_SNIPPET_CHARS = 200
MIN_RELATIVE_SCORE = 0.2
APP_BOOST = 1.25

STOPWORDS = frozenset(
    """
    the and for but not are was were has have had with this that these those from into onto
    its you your our they them their then than there here when what which who whom why how
    all any can could should would will just also very some does did doing done been being
    about after before again still only out off over under too get got she her his him
    """.split()
)


def query_tokens(*texts: str) -> list[str]:
    """Case-folded words of at least 3 characters, minus stopwords, de-duplicated, at most 32.

    Diacritics are stripped, as the index's ``unicode61`` tokenizer does, so "café" meets
    "cafe". Earlier texts win the 32-token budget, so callers pass the most telling first.
    """
    seen: list[str] = []
    for text in texts:
        folded = "".join(ch for ch in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(ch))
        for word in re.findall(r"[^\W_]+", folded):
            if len(word) >= MIN_TOKEN_CHARS and word not in STOPWORDS and word not in seen:
                seen.append(word)
                if len(seen) == MAX_TOKENS:
                    return seen
    return seen


def find_candidates(
    texts: list[str],
    *,
    boost_project_id: Optional[str],  # noqa: UP007
    db_path: Path,
    public_url: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Rank open tickets in all projects against ``texts``; best first, at most ``limit``."""
    tokens = query_tokens(*texts)
    if not tokens:
        return []
    # Tokens are alphanumeric, so quoting each one makes any FTS5 syntax in a report inert.
    match = " OR ".join(f'"{t}"' for t in tokens)
    best: dict[str, dict[str, object]] = {}
    for row in db.search_ticket_text(match, db_path=db_path):
        tid = str(row["ticket_id"])
        if tid not in best:  # rows arrive best first
            best[tid] = row
    scored: list[tuple[float, dict[str, object], dict[str, object]]] = []
    for tid, row in best.items():
        ticket = db.get_ticket(tid, db_path)
        if ticket is None:
            continue
        score = -float(str(row["rank"]))
        if boost_project_id is not None and ticket["project_id"] == boost_project_id:
            score *= APP_BOOST
        scored.append((score, row, ticket))
    if not scored:
        return []
    scored.sort(key=lambda item: -item[0])
    top = scored[0][0]
    out: list[dict[str, Any]] = []
    for score, row, ticket in scored:
        relative = round(score / top, 3) if top > 0 else 1.0
        if relative < MIN_RELATIVE_SCORE or len(out) == limit:
            break
        out.append(
            {
                "id": ticket["id"],
                "title": ticket["title"],
                "project": _project_name(ticket["project_id"], db_path),
                "state": ticket["state"],
                "sightings": ticket["sightings"],
                "score": relative,
                "matched_in": row["kind"],
                "snippet": str(row["snippet"])[:MAX_SNIPPET_CHARS],
                "url": f"{public_url}/dashboard/tickets/{ticket['id']}",
            }
        )
    return out


def _project_name(project_id: object, db_path: Path) -> Optional[str]:  # noqa: UP007
    if project_id is None:
        return None
    row = db.get_project(str(project_id), db_path)
    return str(row["name"]) if row else str(project_id)
