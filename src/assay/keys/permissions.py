# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""What each kind of API key may do — the one rule every key-authed surface asks.

An ``app`` key ships inside a website's public bundle, so it may only send reports
(``/ingest``, ``/ping``). Baselines are a human sign-off: no key of any kind may change one.
Ticket tools have their own, stricter rule in ``assay.tickets.tools.call_ticket_tool``.
"""

from __future__ import annotations

from typing import Any, Optional

from assay.contracts.manifest import TOOLS

BASELINE_CHANGE_TOOLS = frozenset({"set_baseline", "approve_baseline", "reject_baseline"})

# An allowlist, so a kind added later starts with report-sending only.
_KINDS_BEYOND_REPORTS = frozenset({"client", "service"})

BASELINE_REFUSAL = (
    "API keys cannot set, approve or reject baselines. A person does this in the Assay "
    "dashboard or with the local `assay baseline` command."
)
APP_KEY_REFUSAL = "app keys can only send reports; this needs a client or service key"


def app_key_refusal(kind: str) -> Optional[str]:  # noqa: UP007
    """Why this kind of key may not go beyond sending reports, or None if it may."""
    return None if kind in _KINDS_BEYOND_REPORTS else APP_KEY_REFUSAL


def tool_refusal(kind: str, tool: str) -> Optional[str]:  # noqa: UP007
    """Why this kind of key may not call a verification tool, or None if it may."""
    if tool in BASELINE_CHANGE_TOOLS:
        return BASELINE_REFUSAL
    return app_key_refusal(kind)


def usable_tools(kind: str) -> list[dict[str, Any]]:
    """The verification tools this kind of key may call."""
    return [t for t in TOOLS if tool_refusal(kind, t["name"]) is None]
