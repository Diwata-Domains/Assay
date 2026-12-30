# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Call tokens from the MCP hub: Key has already allowed one agent to call one tool.

A token replaces an Assay key on ``/mcp/v1``. It is good for a minute, for the one tool it names,
and it says which agent is calling. ``ASSAY_CALL_KEYS_URL`` is where Key publishes its public
keys; with that unset, every token is refused.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import anyio
import httpx
from starlette.types import Message, Receive

from assay._vendor.warden.calls import CallToken, verify_call_token
from assay._vendor.warden.exceptions import UnknownSigningKey
from assay.keys.store import KeyMatch

LISTING = "tools/list"
MAX_BODY_BYTES = 4 * 1024 * 1024  # the MCP library's own limit
# A made-up signing key id makes us ask Key again, so don't do it more often than this.
REFETCH_SECONDS = 10.0
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None  # noqa: UP007  (replaced in tests)


class BodyTooLarge(Exception):
    """The request body is over the limit."""


@dataclass
class KeyCache:
    keys: dict[str, Any] = field(default_factory=dict)
    fetched_at: float = float("-inf")
    lock: anyio.Lock = field(default_factory=anyio.Lock)

    async def refresh(self) -> None:
        """Fetch Key's public keys, at most once per interval. On failure, keep what we have."""
        async with self.lock:
            url = os.environ.get("ASSAY_CALL_KEYS_URL", "")
            if not url or time.monotonic() - self.fetched_at < REFETCH_SECONDS:
                return
            self.fetched_at = time.monotonic()
            try:
                async with httpx.AsyncClient(transport=_TRANSPORT, timeout=5.0) as client:
                    response = await client.get(url)
                keys = response.json() if response.status_code == 200 else None
            except (httpx.HTTPError, ValueError):
                return
            if isinstance(keys, dict) and isinstance(keys.get("keys"), list):
                self.keys = keys


_cache = KeyCache()


async def verify(token: str, tool: str) -> CallToken:
    """What the token says, if it allows this tool now. Raises a WardenError otherwise."""
    if not os.environ.get("ASSAY_CALL_KEYS_URL"):
        raise UnknownSigningKey("call tokens are not turned on")
    cache = _cache
    try:
        return verify_call_token(token, "assay", tool, cache.keys or {"keys": []})
    except UnknownSigningKey:
        await cache.refresh()
        return verify_call_token(token, "assay", tool, cache.keys or {"keys": []})


def caller(call: CallToken) -> KeyMatch:
    """The agent, as the rest of Assay knows callers: tickets and limits go by its name."""
    return KeyMatch(key_id=f"hub:{call.agent}", project_id=None, label=call.agent, kind="client")


def tool_wanted(body: bytes) -> Optional[str]:  # noqa: UP007
    """The catalog name of what a request asks for, or None if a token can't cover it."""
    try:
        rpc = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(rpc, dict):
        return None
    if rpc.get("method") == LISTING:
        return LISTING
    params = rpc.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if rpc.get("method") != "tools/call" or not isinstance(name, str) or not name:
        return None
    return f"assay.{name}"


async def read_body(receive: Receive) -> tuple[bytes, Receive]:
    """The whole body, and a ``receive`` that hands it on to the next app."""
    body = b""
    more = True
    while more:
        message = await receive()
        if message["type"] != "http.request":
            break
        body += message.get("body", b"")
        more = message.get("more_body", False)
        if len(body) > MAX_BODY_BYTES:
            raise BodyTooLarge
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return body, replay
