# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests: /mcp/v1 with a call token from the MCP hub instead of an Assay key."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from assay.ingest.app import app
from assay.keys import call_token
from assay.keys.store import create_key
from assay.store import db
from assay.tickets.tools import TICKET_TOOLS

FILE = "assay.file_ticket"


class Key:
    """The Key service: signs tokens and publishes its public key."""

    def __init__(self) -> None:
        self.fetches = 0
        self.down = False
        self.replace()

    def replace(self) -> None:
        self.private = Ed25519PrivateKey.generate()
        self.kid = f"k{id(self.private)}"

    def token(self, tool: str = FILE, *, signer: Ed25519PrivateKey | None = None, **changes: Any) -> str:
        now = datetime.now(tz=timezone.utc)
        claims = {
            "iss": "key", "aud": "assay", "sub": "person-1", "agent": "claude-code", "context": "circle:diwata",
            "role": "owner", "tool": tool, "jti": "d-1", "iat": now, "exp": now + timedelta(seconds=60),
        } | changes  # fmt: skip
        headers = {"kid": self.kid, "typ": "diwata-call+jwt"}
        return jwt.encode(claims, signer or self.private, algorithm="EdDSA", headers=headers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.fetches += 1
        if self.down:
            raise httpx.ConnectError("down")
        x = base64.urlsafe_b64encode(self.private.public_key().public_bytes_raw()).rstrip(b"=").decode()
        jwk = {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "kid": self.kid, "x": x}
        return httpx.Response(200, json={"keys": [jwk]})


@pytest.fixture()
def key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Key:
    app.state.key_store = str(tmp_path / "keys.json")
    app.state.store_db = str(tmp_path / "store.db")
    app.state.output_dir = str(tmp_path / "out")
    db.init_db(tmp_path / "store.db")
    service = Key()
    monkeypatch.setenv("ASSAY_CALL_KEYS_URL", "http://key.test/.well-known/jwks.json")
    monkeypatch.setattr(call_token, "_TRANSPORT", httpx.MockTransport(service))
    monkeypatch.setattr(call_token, "_cache", call_token.KeyCache())
    return service


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(app, follow_redirects=False) as c:
        yield c


def _post(client: TestClient, body: Any, token: str | None, **extra: str) -> httpx.Response:
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", **extra}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    content = body if isinstance(body, (bytes, str)) else json.dumps(body)
    return client.post("/mcp/v1", content=content, headers=headers)


def _rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def _call(name: str = "file_ticket", **args: Any) -> dict[str, Any]:
    return _rpc("tools/call", {"name": name, "arguments": args or {"title": "Broken"}})


def _tickets() -> list[Any]:
    return list(db.list_tickets(db_path=Path(app.state.store_db)))


def test_a_token_files_a_ticket_reported_by_the_agent(key: Key, client: TestClient) -> None:
    resp = _post(client, _call(title="Broken", reporter="someone-else"), key.token())
    assert resp.status_code == 200, resp.text
    assert "isError" not in resp.json()["result"] or not resp.json()["result"]["isError"]
    (ticket,) = _tickets()
    assert ticket["reporter"] == "claude-code"


def test_a_token_for_another_tool_is_refused(key: Key, client: TestClient) -> None:
    for tool in ("assay.comment_ticket", "tools/list", "diwa.file_ticket", "file_ticket"):
        assert _post(client, _call(), key.token(tool)).status_code == 401
    assert _tickets() == []


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "diwa"},
        {"iss": "gate"},
        {"signer": Ed25519PrivateKey.generate()},
        {"iat": datetime(2026, 1, 1, tzinfo=timezone.utc), "exp": datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)},
    ],
)
def test_a_bad_token_is_refused(key: Key, client: TestClient, changes: dict[str, Any]) -> None:
    assert _post(client, _call(), key.token(**changes)).status_code == 401
    assert _tickets() == []


def test_a_token_still_cannot_change_a_baseline(key: Key, client: TestClient) -> None:
    resp = _post(client, _call("approve_baseline", verification_id="v"), key.token("assay.approve_baseline"))
    assert resp.json()["result"]["isError"] is True


def test_a_listing_token_lists_and_calls_nothing(key: Key, client: TestClient) -> None:
    listing = key.token("tools/list")
    tools = _post(client, _rpc("tools/list", {}), listing).json()["result"]["tools"]
    levels = {t["name"]: t["_meta"]["diwata/level"] for t in tools if t["name"] in {x["name"] for x in TICKET_TOOLS}}
    assert set(levels) == {t["name"] for t in TICKET_TOOLS}
    assert (levels["get_ticket"], levels["file_ticket"]) == ("L0", "L3")
    assert _post(client, _rpc("tools/list", {}), key.token()).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"[]",
        json.dumps([_call()]),
        json.dumps(_rpc("initialize", {})),
        json.dumps(_rpc("tools/call", {})),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "file_ticket"}),
        json.dumps(_rpc("tools/call", {"name": ["file_ticket"]})),
    ],
)
def test_a_token_is_only_good_for_one_plain_request(key: Key, client: TestClient, body: Any) -> None:
    assert _post(client, body, key.token()).status_code == 401
    assert _tickets() == []


def test_a_body_that_names_two_tools_cannot_run_the_other_one(key: Key, client: TestClient) -> None:
    for first, second in (("file_ticket", "list_projects"), ("list_projects", "file_ticket")):
        body = (
            '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":'
            f'{{"name":"{first}","name":"{second}","arguments":{{"title":"x"}}}}}}'
        )
        _post(client, body, key.token("assay.list_projects"))
    assert _tickets() == []


def test_an_oversized_body_is_refused(key: Key, client: TestClient) -> None:
    assert _post(client, b" " * (call_token.MAX_BODY_BYTES + 1), key.token()).status_code == 413


def test_without_keys_address_every_token_is_refused(
    key: Key, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ASSAY_CALL_KEYS_URL")
    assert _post(client, _call(), key.token()).status_code == 401
    assert key.fetches == 0


def test_when_key_is_down_a_known_key_still_works_and_an_unknown_one_does_not(key: Key, client: TestClient) -> None:
    key.down = True
    assert _post(client, _call(), key.token()).status_code == 401
    key.down = False
    call_token._cache.fetched_at = float("-inf")
    assert _post(client, _call(), key.token()).status_code == 200
    key.down = True
    assert _post(client, _call(), key.token()).status_code == 200


def test_a_replaced_signing_key_is_fetched_once(key: Key, client: TestClient) -> None:
    assert _post(client, _call(), key.token()).status_code == 200
    key.replace()
    call_token._cache.fetched_at = float("-inf")
    assert _post(client, _call(), key.token()).status_code == 200
    assert key.fetches == 2


def test_made_up_signing_keys_cannot_make_assay_flood_key(key: Key, client: TestClient) -> None:
    good = key.token()
    assert _post(client, _call(), good).status_code == 200
    forged = Key()
    for _ in range(5):
        assert _post(client, _call(), forged.token()).status_code == 401
    assert key.fetches == 1


def test_a_key_and_a_token_together_are_refused(key: Key, client: TestClient) -> None:
    raw = create_key(app.state.key_store, label="codex", kind="client")
    assert _post(client, _call(), key.token(), **{"X-Assay-Key": raw}).status_code == 400
    assert _tickets() == []


def test_an_assay_key_still_works_without_the_hub(
    key: Key, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ASSAY_CALL_KEYS_URL")
    raw = create_key(app.state.key_store, label="codex", kind="client")
    assert _post(client, _call(), None, **{"X-Assay-Key": raw}).status_code == 200
    assert _tickets()[0]["reporter"] == "codex"


def test_removing_keys_address_stops_tokens_even_with_its_keys_in_memory(
    key: Key, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _post(client, _call(), key.token()).status_code == 200
    monkeypatch.delenv("ASSAY_CALL_KEYS_URL")
    assert _post(client, _call(), key.token()).status_code == 401


def test_the_tool_that_runs_must_be_the_one_the_token_names(
    key: Key, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if the check before it were to read the body differently from the MCP library."""
    monkeypatch.setattr(call_token, "tool_wanted", lambda body: "assay.list_projects")
    result = _post(client, _call(), key.token("assay.list_projects")).json()["result"]
    assert result["isError"] is True
    assert _tickets() == []


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_a_token_is_only_good_for_post(key: Key, client: TestClient, method: str) -> None:
    headers = {"Authorization": f"Bearer {key.token()}", "Accept": "application/json, text/event-stream"}
    resp = client.request(method, "/mcp/v1", json=_call(), headers=headers)
    assert resp.status_code == 405
    assert _tickets() == []
