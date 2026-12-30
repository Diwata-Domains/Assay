# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""API key store — create, list, revoke, and verify keys with bcrypt hashing."""

from __future__ import annotations

import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, cast

import bcrypt


class KeyStoreError(Exception):
    """Raised when the key store is unreadable, malformed, or a key is not found."""


KEY_KINDS = ("client", "app", "service")
DEFAULT_DAILY_TICKET_LIMIT = 50


def _kind_of(entry: dict[str, object]) -> str:
    """Stored kind, else inferred: app when project-bound, otherwise service. Never client.

    A stored kind this version doesn't know gets the least access, app.
    """
    kind = entry.get("kind")
    if kind is not None:
        return kind if isinstance(kind, str) and kind in KEY_KINDS else "app"
    return "app" if entry.get("project_id") else "service"


def _limit_of(entry: dict[str, object]) -> int:
    limit = entry.get("daily_ticket_limit")
    if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
        return limit
    return DEFAULT_DAILY_TICKET_LIMIT


@dataclass(frozen=True)
class KeyMatch:
    """A verified key: its id plus the project it belongs to (None for legacy keys)."""

    key_id: str
    project_id: Optional[str]  # noqa: UP007
    label: str = ""
    kind: str = "service"
    daily_ticket_limit: int = 50


def _now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(path: Path) -> dict[str, object]:
    if not path.exists():
        return {"version": "1", "keys": []}
    try:
        data: dict[str, object] = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        raise KeyStoreError(f"failed to read key store {path}: {exc}") from exc
    return data


def _save(path: Path, data: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def create_key(
    store_path: str,
    label: Optional[str] = None,  # noqa: UP007
    project_id: Optional[str] = None,  # noqa: UP007
    kind: Optional[str] = None,  # noqa: UP007
    daily_ticket_limit: int = DEFAULT_DAILY_TICKET_LIMIT,
) -> str:
    """Generate a new API key, store its bcrypt hash, return the raw key.

    The raw key is returned exactly once and never stored. ``kind=None`` infers
    ``app`` when project-bound, else ``service``. A ``client`` key needs a label
    (unique among active client keys) and cannot be project-bound.
    """
    if kind is not None and kind not in KEY_KINDS:
        raise KeyStoreError(f"unknown key kind '{kind}' (expected one of {', '.join(KEY_KINDS)})")
    if daily_ticket_limit < 0:
        raise KeyStoreError("daily_ticket_limit must be >= 0")
    path = Path(store_path).expanduser()
    data = _load(path)
    keys: list[dict[str, object]] = cast(list[dict[str, object]], data.get("keys", []))

    if kind == "client":
        if not label:
            raise KeyStoreError("client keys require a label")
        if project_id:
            raise KeyStoreError("client keys cannot be bound to a project")
        for existing in keys:
            if (
                not existing.get("revoked")
                and _kind_of(existing) == "client"
                and existing.get("label") == label
            ):
                raise KeyStoreError(f"client label '{label}' already in use")
    resolved_kind = kind or ("app" if project_id else "service")

    raw = secrets.token_urlsafe(32)
    hashed = bcrypt.hashpw(raw.encode(), bcrypt.gensalt()).decode()
    key_id = str(uuid.uuid4())

    keys.append(
        {
            "id": key_id,
            "label": label or key_id,
            "hash": hashed,
            "created_at": _now(),
            "revoked": False,
            "revoked_at": None,
            "project_id": project_id,
            "kind": resolved_kind,
            "daily_ticket_limit": daily_ticket_limit,
        }
    )
    data["keys"] = keys
    _save(path, data)
    return raw


def list_keys(store_path: str) -> list[dict[str, object]]:
    """Return all key entries (id, label, created_at, revoked) — no hashes."""
    path = Path(store_path).expanduser()
    data = _load(path)
    keys: list[dict[str, object]] = cast(list[dict[str, object]], data.get("keys", []))
    return [
        {
            "id": k["id"],
            "label": k["label"],
            "created_at": k["created_at"],
            "revoked": k["revoked"],
            "revoked_at": k["revoked_at"],
            "project_id": k.get("project_id"),
            "kind": _kind_of(k),
            "daily_ticket_limit": _limit_of(k),
        }
        for k in keys
    ]


def revoke_key(store_path: str, key_id: str) -> None:
    """Mark a key as revoked. Raises KeyStoreError if the ID is not found."""
    path = Path(store_path).expanduser()
    data = _load(path)
    keys: list[dict[str, object]] = cast(list[dict[str, object]], data.get("keys", []))

    for key in keys:
        if key["id"] == key_id:
            if key["revoked"]:
                raise KeyStoreError(f"key {key_id} is already revoked")
            key["revoked"] = True
            key["revoked_at"] = _now()
            data["keys"] = keys
            _save(path, data)
            return

    raise KeyStoreError(f"key {key_id} not found")


def verify_key_project(store_path: str, raw: str) -> Optional[KeyMatch]:  # noqa: UP007
    """Return a KeyMatch for the first active key matching ``raw``, else None.

    Revoked keys are skipped, so a revoked project-bound key resolves to None.
    """
    path = Path(store_path).expanduser()
    data = _load(path)
    keys: list[dict[str, object]] = cast(list[dict[str, object]], data.get("keys", []))

    for key in keys:
        if key.get("revoked"):
            continue
        stored_hash = str(key.get("hash", ""))
        if stored_hash and bcrypt.checkpw(raw.encode(), stored_hash.encode()):
            pid = key.get("project_id")
            return KeyMatch(
                key_id=str(key.get("id", "")),
                project_id=cast(Optional[str], pid),
                label=str(key.get("label", "")),
                kind=_kind_of(key),
                daily_ticket_limit=_limit_of(key),
            )
    return None


def verify_key(store_path: str, raw: str) -> bool:
    """Return True if raw matches any active (non-revoked) key hash."""
    return verify_key_project(store_path, raw) is not None
