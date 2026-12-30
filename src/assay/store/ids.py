# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Verification ids that arrive with an API key.

An id names files on disk and one stored result, and storing a result replaces any other with the
same id, an approved baseline included. So a caller may only bring an id that is new and safe to
use as a file name. The local CLI is run by a person and isn't limited this way.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Optional

from assay.store.db import StoreError, _connect

# No dots or slashes. An id also can't look like another file here: an id's own diff image ends in
# `_diff`, and the local CLI's runner writes `screenshot` and `step-<n>-<label>`.
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_RESERVED = re.compile(r"screenshot|step-.*|.*_diff", re.IGNORECASE)


def id_problem(verification_id: object, db_path: Path) -> Optional[str]:  # noqa: UP007
    """Why a caller may not use this verification id, or None if they may."""
    if not isinstance(verification_id, str) or not _SAFE.fullmatch(verification_id):
        return "verification_id may only use letters, digits, - and _, up to 128 characters"
    if _RESERVED.fullmatch(verification_id):
        return "verification_id may not be screenshot, start with step- or end in _diff"
    if db_path.exists() and _taken(verification_id, db_path):
        return f"verification_id {verification_id} is already used; leave it out or use a new one"
    return None


def _taken(verification_id: str, db_path: Path) -> bool:
    """Ignores case, because some file systems do."""
    try:
        with _connect(db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM packets WHERE verification_id = ? COLLATE NOCASE LIMIT 1", (verification_id,)
            ).fetchone()
    except sqlite3.Error as exc:
        raise StoreError(f"id check failed: {exc}") from exc
    return row is not None
