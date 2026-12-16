"""Tests: key kinds (client / app / service) in the key store."""

from __future__ import annotations

import json
from pathlib import Path

import bcrypt
import pytest

from assay.keys.store import (
    KEY_KINDS,
    KeyStoreError,
    create_key,
    list_keys,
    revoke_key,
    verify_key_project,
)


def _legacy_entry(key_id: str, raw: str, project_id: str | None) -> dict[str, object]:
    return {
        "id": key_id,
        "label": key_id,
        "hash": bcrypt.hashpw(raw.encode(), bcrypt.gensalt()).decode(),
        "created_at": "2026-01-01T00:00:00Z",
        "revoked": False,
        "revoked_at": None,
        "project_id": project_id,
    }


def test_legacy_key_without_kind_reads_as_app_or_service(tmp_path: Path) -> None:
    store = tmp_path / "keys.json"
    data = {
        "version": "1",
        "keys": [_legacy_entry("k-app", "raw-app", "p1"), _legacy_entry("k-svc", "raw-svc", None)],
    }
    store.write_text(json.dumps(data, indent=2))
    before = store.read_text()

    app_match = verify_key_project(str(store), "raw-app")
    svc_match = verify_key_project(str(store), "raw-svc")
    assert app_match is not None and svc_match is not None
    assert app_match.kind == "app"
    assert svc_match.kind == "service"
    assert app_match.daily_ticket_limit == 50
    assert svc_match.daily_ticket_limit == 50
    kinds = {k["id"]: k["kind"] for k in list_keys(str(store))}
    assert kinds == {"k-app": "app", "k-svc": "service"}
    assert store.read_text() == before  # nothing rewrites keys.json


def test_client_key_verifies_with_label_and_kind(tmp_path: Path) -> None:
    store = str(tmp_path / "keys.json")
    raw = create_key(store, label="claude-code", kind="client", daily_ticket_limit=7)
    match = verify_key_project(store, raw)
    assert match is not None
    assert (match.kind, match.label, match.project_id, match.daily_ticket_limit) == (
        "client",
        "claude-code",
        None,
        7,
    )


def test_client_key_label_unique(tmp_path: Path) -> None:
    store = str(tmp_path / "keys.json")
    create_key(store, label="claude-code", kind="client")
    with pytest.raises(KeyStoreError, match="client label 'claude-code' already in use"):
        create_key(store, label="claude-code", kind="client")


def test_client_key_requires_label(tmp_path: Path) -> None:
    with pytest.raises(KeyStoreError):
        create_key(str(tmp_path / "keys.json"), kind="client")


def test_client_key_cannot_be_project_bound(tmp_path: Path) -> None:
    with pytest.raises(KeyStoreError):
        create_key(str(tmp_path / "keys.json"), label="x", project_id="p1", kind="client")


def test_unknown_kind_rejected(tmp_path: Path) -> None:
    assert KEY_KINDS == ("client", "app", "service")
    with pytest.raises(KeyStoreError):
        create_key(str(tmp_path / "keys.json"), label="x", kind="admin")


def test_revoked_client_label_can_be_reused(tmp_path: Path) -> None:
    store = str(tmp_path / "keys.json")
    old = create_key(store, label="claude-code", kind="client")
    old_id = next(k["id"] for k in list_keys(store))
    revoke_key(store, str(old_id))
    assert verify_key_project(store, old) is None
    new = create_key(store, label="claude-code", kind="client")
    match = verify_key_project(store, new)
    assert match is not None and match.kind == "client"


def test_default_kind_inferred_from_binding(tmp_path: Path) -> None:
    store = str(tmp_path / "keys.json")
    bound = create_key(store, label="a", project_id="p1")
    unbound = create_key(store, label="b")
    bm = verify_key_project(store, bound)
    um = verify_key_project(store, unbound)
    assert bm is not None and um is not None
    assert (bm.kind, um.kind) == ("app", "service")
