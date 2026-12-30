# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Assay MCP server over streamable HTTP at ``/mcp/v1``.

Stateless with JSON responses, so a caller can send a single ``tools/call`` POST with no
``initialize`` handshake. Every request must carry a valid ``X-Assay-Key``, or a call token from the
MCP hub (``Authorization: Bearer``, see ``assay.keys.call_token``) for the tool it calls; the verified
``KeyMatch`` rides the ASGI scope state into the handlers. Ticket tools need a client key
(enforced by ``call_ticket_tool``); verification tools follow ``assay.keys.permissions``, like
``/mcp/call``. ``tools/list`` shows only what the calling key may use.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Optional

import anyio
from mcp import types
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from assay._vendor.warden.exceptions import WardenError
from assay.api.mcp import dispatch_verification_tool
from assay.contracts.manifest import TOOLS
from assay.keys import call_token
from assay.keys.permissions import BASELINE_CHANGE_TOOLS, tool_refusal, usable_tools
from assay.keys.store import KeyMatch, verify_key_project
from assay.tickets.tools import TICKET_TOOL_LEVELS, TICKET_TOOLS, TicketToolError, call_ticket_tool

_VERIFICATION_NAMES = frozenset(t["name"] for t in TOOLS) | BASELINE_CHANGE_TOOLS
_TICKET_NAMES = frozenset(t["name"] for t in TICKET_TOOLS)


def _public_url() -> str:
    return os.environ.get("ASSAY_PUBLIC_URL", "https://assay.diwata.domains").rstrip("/")


async def _list_tools(
    ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    caller, _ = _app_state(ctx)
    ticket_tools = TICKET_TOOLS if caller.kind == "client" else []
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name=t["name"],
                description=t["description"],
                input_schema=t["input_schema"],
                _meta={"diwata/level": TICKET_TOOL_LEVELS[t["name"]]} if t["name"] in TICKET_TOOL_LEVELS else None,
            )
            for t in [*usable_tools(caller.kind), *ticket_tools]
        ]
    )


def _ok(payload: Any) -> types.CallToolResult:
    safe = json.loads(json.dumps(payload, default=str))
    structured = safe if isinstance(safe, dict) else {"result": safe}
    return types.CallToolResult(
        content=[types.TextContent(text=json.dumps(structured))],
        structured_content=structured,
    )


def _error(message: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=message)], is_error=True)


def _app_state(ctx: ServerRequestContext[Any]) -> tuple[KeyMatch, Any]:
    request = ctx.request
    caller = getattr(request.state, "assay_caller", None) if isinstance(request, Request) else None
    if not isinstance(request, Request) or not isinstance(caller, KeyMatch):
        raise RuntimeError("no verified caller on the request")
    return caller, request.app.state


async def _call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
    caller, state = _app_state(ctx)
    name = params.name
    args = params.arguments or {}
    # The gate read the body to check the token. Make sure this is the same tool it saw.
    allowed_tool = getattr(ctx.request.state, "assay_call_tool", None) if ctx.request else None
    if allowed_tool is not None and allowed_tool != f"assay.{name}":
        return _error("this token is for another tool")
    store_db = str(getattr(state, "store_db", "~/.assay/store.db"))

    if name in _TICKET_NAMES:
        db_path = Path(store_db).expanduser()
        try:
            out = await anyio.to_thread.run_sync(
                lambda: call_ticket_tool(name, caller, args, db_path=db_path, public_url=_public_url())
            )
        except TicketToolError as exc:
            return _error(str(exc))
        return _ok(out)

    if name in _VERIFICATION_NAMES:
        refusal = tool_refusal(caller.kind, name)
        if refusal is not None:
            return _error(refusal)
        output_dir = str(getattr(state, "output_dir", "./assay-output"))
        res = await anyio.to_thread.run_sync(
            lambda: dispatch_verification_tool(name, args, store_db=store_db, output_dir=output_dir)
        )
        if res["error"] is not None:
            return _error(str(res["error"]))
        return _ok(res["result"])

    return _error(f"unknown tool {name!r}")


server: Server[Any] = Server("assay", on_list_tools=_list_tools, on_call_tool=_call_tool)


def _new_session_manager() -> StreamableHTTPSessionManager:
    return StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)


session_manager = _new_session_manager()
_manager_used = False


@contextlib.asynccontextmanager
async def lifespan() -> AsyncIterator[None]:
    """Run a session manager for one app lifespan.

    A manager's ``run()`` can only be entered once, so each lifespan after the first gets a
    fresh one; ``asgi_app`` looks the module attribute up per request.
    """
    global session_manager, _manager_used
    if _manager_used:
        session_manager = _new_session_manager()
    _manager_used = True
    async with session_manager.run():
        yield


def _header(scope: Scope, name: bytes) -> Optional[str]:  # noqa: UP007
    for key, value in scope.get("headers", []):
        if key == name:
            return bytes(value).decode("latin-1")
    return None


class _AssayKeyGate:
    """ASGI entry: 401 unless ``X-Assay-Key`` verifies, 405 unless POST, then the session manager."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return
        raw = _header(scope, b"x-assay-key")
        scheme, _, token = (_header(scope, b"authorization") or "").partition(" ")
        if scheme.lower() == "bearer":
            if raw:
                await JSONResponse({"detail": "send a key or a call token, not both"}, status_code=400)(
                    scope, receive, send
                )
                return
            await self._with_token(token.strip(), scope, receive, send)
            return
        if not raw:
            await JSONResponse({"detail": "missing X-Assay-Key header"}, status_code=401)(scope, receive, send)
            return
        key_store = str(getattr(scope["app"].state, "key_store", "~/.assay/keys.json"))
        match = await anyio.to_thread.run_sync(verify_key_project, key_store, raw)
        if match is None:
            await JSONResponse({"detail": "invalid or revoked API key"}, status_code=401)(scope, receive, send)
            return
        if scope["method"] != "POST":
            await JSONResponse({"detail": "method not allowed"}, status_code=405, headers={"Allow": "POST"})(
                scope, receive, send
            )
            return
        scope["state"] = {**scope.get("state", {}), "assay_caller": match}
        await session_manager.handle_request(scope, receive, send)

    async def _with_token(self, token: str, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] != "POST":  # a GET would open a stream that never ends
            await JSONResponse({"detail": "method not allowed"}, status_code=405, headers={"Allow": "POST"})(
                scope, receive, send
            )
            return
        try:
            body, receive = await call_token.read_body(receive)
        except call_token.BodyTooLarge:
            await JSONResponse({"detail": "request body too large"}, status_code=413)(scope, receive, send)
            return
        tool = call_token.tool_wanted(body)
        try:
            call = await call_token.verify(token, tool) if tool else None
        except WardenError:
            call = None
        if call is None:
            await JSONResponse({"detail": "invalid call token for this request"}, status_code=401)(
                scope, receive, send
            )
            return
        state = {"assay_caller": call_token.caller(call), "assay_call_tool": call.tool}
        scope["state"] = {**scope.get("state", {}), **state}
        await session_manager.handle_request(scope, receive, send)


asgi_app = _AssayKeyGate()
