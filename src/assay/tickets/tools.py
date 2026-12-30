# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Agent-facing ticket tools, independent of any transport.

Identity (reporter, comment author) comes only from the verified caller, never from
arguments. No tool can move a ticket to done, canceled or back via reopen.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, cast

from grain_contracts.verification import Priority, State

from assay.keys.store import KeyMatch
from assay.store import db
from assay.store.db import StoreError
from assay.tickets.matching import find_candidates

MAX_TITLE_CHARS = 200
MAX_DESCRIPTION_BYTES = 20480
MAX_COMMENT_BYTES = 10240
MAX_SOURCE_BYTES = 4096
MAX_LIST_LIMIT = 100
DEFAULT_LIST_LIMIT = 20
MAX_DUPLICATES = 5
MAX_REPORT_BYTES = MAX_DESCRIPTION_BYTES
MAX_SEARCH_TERMS = 10
MAX_SEARCH_TERM_CHARS = 100

_SEVERITIES = ["info", "warning", "error", "critical"]
_PRIORITIES = [p.value for p in Priority]
_TASK_ID = re.compile(r"^TASK-\d{4,}$")
_SOURCE_KEYS = ("repo", "path", "line", "url", "session", "commit", "app", "page")
_CONTEXT_KEYS = ("app", "url", "page", "session", "commit")
_CLOSED = {State.DONE.value, State.CANCELED.value}


class TicketToolError(Exception):
    """Raised with an agent-facing message when a tool call is refused or invalid."""


def _obj(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


_STR = {"type": "string"}

TICKET_TOOLS: list[dict[str, Any]] = [
    {
        "name": "file_ticket",
        "description": (
            "File a new ticket; it lands in triage. When a person reports a problem, use "
            "report_issue instead. Call list_tickets first and comment_ticket "
            "on an existing ticket instead of filing a duplicate. Possible duplicates are "
            "returned but never block filing."
        ),
        "input_schema": _obj(
            {
                "title": {"type": "string", "description": f"Up to {MAX_TITLE_CHARS} characters."},
                "severity": {"type": "string", "enum": _SEVERITIES},
                "description": {
                    "type": "string",
                    "description": f"Up to {MAX_DESCRIPTION_BYTES} bytes.",
                },
                "priority": {"type": "string", "enum": _PRIORITIES},
                "labels": {"type": "array", "items": _STR},
                "project": {"type": "string", "description": "Project name or id."},
                "parent_id": {"type": "string", "description": "Parent ticket id."},
                "source": {
                    "type": "object",
                    "description": "Where this came from; keys repo, path, line, url, session, commit.",
                    "properties": {
                        **{k: _STR for k in _SOURCE_KEYS if k != "line"},
                        "line": {"type": "integer"},
                    },
                },
            },
            ["title"],
        ),
    },
    {
        "name": "report_issue",
        "description": (
            "Use this whenever a person reports a problem. Call it first with only the report "
            "(plus title, search_terms and context): that call never writes and returns open "
            "tickets in all projects that may be the same issue. If one looks like the same "
            "problem, show it to the person (id, title, project) and ask whether to add this "
            "report to it. Call again with append_to=<id> only after they say yes; that adds a "
            "comment and one sighting. If they say no or nothing matches, ask, then call again "
            "with file_new=true and a title. Put rewordings and synonyms in search_terms."
        ),
        "input_schema": _obj(
            {
                "report": {
                    "type": "string",
                    "description": f"The report in the person's words. Up to {MAX_REPORT_BYTES} bytes.",
                },
                "title": {
                    "type": "string",
                    "description": f"One-line summary, up to {MAX_TITLE_CHARS} characters. Required with file_new.",
                },
                "search_terms": {
                    "type": "array",
                    "items": _STR,
                    "description": (
                        f"Up to {MAX_SEARCH_TERMS} rewordings or synonyms, each up to "
                        f"{MAX_SEARCH_TERM_CHARS} characters."
                    ),
                },
                "context": {
                    "type": "object",
                    "description": "Where the report came from; every key optional.",
                    "properties": {k: _STR for k in _CONTEXT_KEYS},
                },
                "append_to": {"type": "string", "description": "Ticket id to add this report to, after a yes."},
                "file_new": {"type": "boolean", "description": "File this report as a new ticket."},
                "project": {"type": "string", "description": "Project name or id, for file_new."},
                "severity": {"type": "string", "enum": _SEVERITIES},
                "priority": {"type": "string", "enum": _PRIORITIES},
                "labels": {"type": "array", "items": _STR},
            },
            ["report"],
        ),
    },
    {
        "name": "list_tickets",
        "description": "Search tickets, newest first. Default limit 20, maximum 100.",
        "input_schema": _obj(
            {
                "project": {"type": "string", "description": "Project name or id."},
                "state": {"type": "string", "enum": [s.value for s in State]},
                "label": _STR,
                "reporter": _STR,
                "text": {"type": "string", "description": "Substring of title or description."},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT},
            },
            [],
        ),
    },
    {
        "name": "get_ticket",
        "description": "Get one ticket with its comments and verification packets.",
        "input_schema": _obj({"ticket_id": _STR}, ["ticket_id"]),
    },
    {
        "name": "comment_ticket",
        "description": "Add a comment to a ticket. The author is your key label.",
        "input_schema": _obj(
            {
                "ticket_id": _STR,
                "body": {"type": "string", "description": f"Up to {MAX_COMMENT_BYTES} bytes."},
            },
            ["ticket_id", "body"],
        ),
    },
    {
        "name": "update_ticket",
        "description": "Update priority, severity or labels. State cannot be changed.",
        "input_schema": _obj(
            {
                "ticket_id": _STR,
                "priority": {"type": "string", "enum": _PRIORITIES},
                "severity": {"type": "string", "enum": _SEVERITIES},
                "labels": {"type": "array", "items": _STR},
            },
            ["ticket_id"],
        ),
    },
    {
        "name": "link_ticket_task",
        "description": (
            "Link a todo ticket to a Grain task (TASK-####) and move it to in_progress. "
            "Several tickets may share one task."
        ),
        "input_schema": _obj({"ticket_id": _STR, "grain_task_id": _STR}, ["ticket_id", "grain_task_id"]),
    },
    {
        "name": "list_projects",
        "description": "List the valid projects.",
        "input_schema": _obj({}, []),
    },
]


# How risky each tool is (L0 reads, L3 writes). The MCP hub hides a tool whose level here differs
# from its row in packages/grimoire/grimoire/tools/assay.yaml.
TICKET_TOOL_LEVELS = {
    "list_projects": "L0",
    "list_tickets": "L0",
    "get_ticket": "L0",
    "file_ticket": "L3",
    "report_issue": "L3",
    "comment_ticket": "L3",
    "update_ticket": "L3",
    "link_ticket_task": "L3",
}


def _str_arg(args: dict[str, Any], key: str, *, required: bool = False) -> Optional[str]:  # noqa: UP007
    value = args.get(key)
    if value is None:
        if required:
            raise TicketToolError(f"{key} is required")
        return None
    if not isinstance(value, str):
        raise TicketToolError(f"{key} must be a string")
    if required and not value.strip():
        raise TicketToolError(f"{key} is required")
    return value


def _req(args: dict[str, Any], key: str) -> str:
    return cast(str, _str_arg(args, key, required=True))


def _source_arg(args: dict[str, Any]) -> dict[str, object]:
    value = args.get("source")
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TicketToolError("source must be an object")
    kept: dict[str, object] = {}
    for key in _SOURCE_KEYS:
        if key not in value:
            continue
        item = value[key]
        if key == "line":
            if isinstance(item, bool) or not isinstance(item, int):
                raise TicketToolError("source.line must be an integer")
        elif not isinstance(item, str):
            raise TicketToolError(f"source.{key} must be a string")
        kept[key] = item
    if len(json.dumps(kept).encode("utf-8")) > MAX_SOURCE_BYTES:
        raise TicketToolError(f"source exceeds the {MAX_SOURCE_BYTES}-byte limit")
    return kept


def _labels_arg(args: dict[str, Any]) -> Optional[list[str]]:  # noqa: UP007
    value = args.get("labels")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise TicketToolError("labels must be a list of strings")
    return cast(list[str], value)


def _project_name(project_id: object, db_path: Path) -> Optional[str]:  # noqa: UP007
    if project_id is None:
        return None
    row = db.get_project(str(project_id), db_path)
    return str(row["name"]) if row else str(project_id)


def _valid_projects_hint(db_path: Path) -> str:
    names = [str(p["name"]) for p in db.list_projects(db_path)]
    return ", ".join(names) if names else "(none)"


def _resolve_project_id(ref: str, db_path: Path) -> str:
    row = db.resolve_project(ref, db_path)
    if row is None:
        raise TicketToolError(f"unknown project {ref!r}; valid projects: {_valid_projects_hint(db_path)}")
    return str(row["id"])


def _possible_duplicates(title: str, description: str, db_path: Path) -> list[dict[str, Any]]:
    """Open tickets in any project that may describe the same problem (never blocks filing)."""
    return [
        {"id": c["id"], "title": c["title"], "state": c["state"], "project": c["project"]}
        for c in find_candidates(
            [title, description], boost_project_id=None, db_path=db_path, public_url="", limit=MAX_DUPLICATES
        )
    ]


def _url(public_url: str, ticket_id: object) -> str:
    return f"{public_url}/dashboard/tickets/{ticket_id}"


def _file_ticket(caller: KeyMatch, args: dict[str, Any], db_path: Path, public_url: str) -> dict[str, Any]:
    title = _req(args, "title").strip()
    if len(title) > MAX_TITLE_CHARS:
        raise TicketToolError(f"title exceeds the {MAX_TITLE_CHARS}-character limit")
    description = _str_arg(args, "description") or ""
    if len(description.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
        raise TicketToolError(f"description exceeds the {MAX_DESCRIPTION_BYTES}-byte limit")
    severity = _str_arg(args, "severity") or "info"
    if severity not in _SEVERITIES:
        raise TicketToolError(f"severity must be one of: {', '.join(_SEVERITIES)}")
    priority = _str_arg(args, "priority") or "none"
    if priority not in _PRIORITIES:
        raise TicketToolError(f"priority must be one of: {', '.join(_PRIORITIES)}")
    labels = _labels_arg(args)
    source = _source_arg(args)
    parent_id = _str_arg(args, "parent_id") or None
    if parent_id is not None and db.get_ticket(parent_id, db_path) is None:
        raise TicketToolError(f"parent ticket {parent_id} not found")
    project_ref = _str_arg(args, "project")
    # Spec section 2: a bound key's project wins over any argument.
    if caller.project_id is not None:
        project_id: Optional[str] = caller.project_id  # noqa: UP007
    else:
        project_id = _resolve_project_id(project_ref, db_path) if project_ref else None

    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if db.count_tickets_by_reporter_since(caller.label, since, db_path) >= caller.daily_ticket_limit:
        raise TicketToolError(f"rate limit: {caller.daily_ticket_limit} tickets per 24h for key {caller.label!r}")

    duplicates = _possible_duplicates(title, description, db_path)
    ticket_id = db.insert_ticket(
        title,
        severity,
        priority=priority,
        state=State.TRIAGE,
        project_id=project_id,
        description=description,
        reporter=caller.label,
        source=source,
        parent_id=parent_id,
        labels=labels,
        db_path=db_path,
    )
    return {
        "id": ticket_id,
        "url": _url(public_url, ticket_id),
        "state": State.TRIAGE.value,
        "project": _project_name(project_id, db_path),
        "possible_duplicates": duplicates,
    }


def _search_terms_arg(args: dict[str, Any]) -> list[str]:
    value = args.get("search_terms")
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise TicketToolError("search_terms must be a list of strings")
    if len(value) > MAX_SEARCH_TERMS:
        raise TicketToolError(f"search_terms allows at most {MAX_SEARCH_TERMS} items")
    if any(len(x) > MAX_SEARCH_TERM_CHARS for x in value):
        raise TicketToolError(f"each search term is at most {MAX_SEARCH_TERM_CHARS} characters")
    return cast(list[str], value)


def _context_arg(args: dict[str, Any]) -> dict[str, str]:
    value = args.get("context")
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TicketToolError("context must be an object")
    kept: dict[str, str] = {}
    for key in _CONTEXT_KEYS:
        if key in value:
            if not isinstance(value[key], str):
                raise TicketToolError(f"context.{key} must be a string")
            kept[key] = value[key]
    return kept


def _app_project_id(context: dict[str, str], db_path: Path) -> Optional[str]:  # noqa: UP007
    app = context.get("app", "").strip().lower()
    if not app:
        return None
    row = db.resolve_project(app, db_path)
    return str(row["id"]) if row else None


_SEARCH_NEXT = (
    "Show the closest candidate to the person (id, title, project) and ask whether to add this "
    "report to it. Call report_issue again with append_to=<id> only after they say yes, or with "
    "file_new=true and a title if they say no."
)
_NO_MATCH_NEXT = (
    "No open ticket matches. Tell the person, and after a quick confirmation call report_issue "
    "again with file_new=true and a title."
)


def _report_issue(caller: KeyMatch, args: dict[str, Any], db_path: Path, public_url: str) -> dict[str, Any]:
    report = _req(args, "report")
    if len(report.encode("utf-8")) > MAX_REPORT_BYTES:
        raise TicketToolError(f"report exceeds the {MAX_REPORT_BYTES}-byte limit")
    title = _str_arg(args, "title") or ""
    search_terms = _search_terms_arg(args)
    context = _context_arg(args)
    append_to = _str_arg(args, "append_to") or None
    file_new = args.get("file_new", False)
    if not isinstance(file_new, bool):
        raise TicketToolError("file_new must be a boolean")
    if append_to and file_new:
        raise TicketToolError("use append_to or file_new, not both")

    if append_to:
        return _append_report(caller, append_to, report, context, db_path, public_url)

    if file_new:
        if not title.strip():
            raise TicketToolError("title is required with file_new")
        file_args = {k: args[k] for k in ("severity", "priority", "labels", "project") if k in args}
        file_args.update({"title": title, "description": report, "source": context})
        note: Optional[str] = None  # noqa: UP007
        if "project" not in file_args and context.get("app"):
            app_project = _app_project_id(context, db_path)
            if app_project is not None:
                file_args["project"] = app_project
            else:
                note = (
                    f"context.app {context['app']!r} names no project, so the ticket is unassigned. "
                    f"Valid projects: {_valid_projects_hint(db_path)}"
                )
        out = _file_ticket(caller, file_args, db_path, public_url)
        out.update({"mode": "filed", "sightings": 1})
        if note:
            out["next"] = note
        return out

    candidates = find_candidates(
        [title, *search_terms, report],
        boost_project_id=_app_project_id(context, db_path),
        db_path=db_path,
        public_url=public_url,
        limit=MAX_DUPLICATES,
    )
    return {"mode": "search", "candidates": candidates, "next": _SEARCH_NEXT if candidates else _NO_MATCH_NEXT}


def _append_report(
    caller: KeyMatch,
    ticket_id: str,
    report: str,
    context: dict[str, str],
    db_path: Path,
    public_url: str,
) -> dict[str, Any]:
    ticket = _require_ticket(ticket_id, db_path)
    if str(ticket["state"]) in _CLOSED:
        raise TicketToolError(
            f"ticket {ticket_id} is {ticket['state']} and takes no new reports; "
            "call report_issue with file_new=true (a regression is a new ticket)"
        )
    parts = [f"Reported again (sighting {int(str(ticket['sightings'])) + 1}) by {caller.label}"]
    if context.get("app"):
        parts.append(f"app {context['app']}")
    where = context.get("url") or context.get("page")
    if where:
        parts.append(where)
    body = " · ".join(parts) + "\n\n" + report
    if len(body.encode("utf-8")) > MAX_COMMENT_BYTES:
        raise TicketToolError(
            f"the report is too long for a comment ({MAX_COMMENT_BYTES} bytes with its header); "
            "shorten the report or file_new"
        )
    comment_id, sightings = db.append_sighting(ticket_id, caller.label, body, db_path=db_path)
    return {
        "mode": "appended",
        "ticket_id": ticket_id,
        "comment_id": comment_id,
        "sightings": sightings,
        "project": _project_name(ticket["project_id"], db_path),
        "url": _url(public_url, ticket_id),
    }


def _list_tickets(args: dict[str, Any], db_path: Path) -> dict[str, Any]:
    project_ref = _str_arg(args, "project")
    project_id = _resolve_project_id(project_ref, db_path) if project_ref else None
    raw_limit = args.get("limit", DEFAULT_LIST_LIMIT)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise TicketToolError("limit must be an integer")
    limit = max(1, min(raw_limit, MAX_LIST_LIMIT))
    rows = db.search_tickets(
        project_id=project_id,
        state=_str_arg(args, "state"),
        label=_str_arg(args, "label"),
        reporter=_str_arg(args, "reporter"),
        text=_str_arg(args, "text"),
        limit=limit,
        db_path=db_path,
    )
    tickets = [
        {
            "id": t["id"],
            "title": t["title"],
            "state": t["state"],
            "severity": t["severity"],
            "priority": t["priority"],
            "project": _project_name(t["project_id"], db_path),
            "labels": t["labels"],
            "reporter": t["reporter"],
            "updated_at": t["updated_at"],
        }
        for t in rows
    ]
    return {"tickets": tickets, "count": len(tickets)}


def _require_ticket(ticket_id: str, db_path: Path) -> dict[str, object]:
    ticket = db.get_ticket(ticket_id, db_path)
    if ticket is None:
        raise TicketToolError(f"ticket {ticket_id} not found")
    return ticket


def _with_project(ticket: dict[str, object], db_path: Path) -> dict[str, Any]:
    out: dict[str, Any] = dict(ticket)
    out["project"] = _project_name(ticket["project_id"], db_path)
    return out


def _get_ticket(args: dict[str, Any], db_path: Path, public_url: str) -> dict[str, Any]:
    ticket_id = _req(args, "ticket_id")
    out = _with_project(_require_ticket(ticket_id, db_path), db_path)
    out["comments"] = db.list_ticket_comments(ticket_id, db_path)
    out["packets"] = [
        {"verification_id": p.get("verification_id"), "outcome": p.get("outcome")}
        for p in db.list_packets_for_ticket(ticket_id, db_path)
    ]
    out["url"] = _url(public_url, ticket_id)
    return out


def _comment_ticket(caller: KeyMatch, args: dict[str, Any], db_path: Path) -> dict[str, Any]:
    ticket_id = _req(args, "ticket_id")
    body = _req(args, "body")
    if len(body.encode("utf-8")) > MAX_COMMENT_BYTES:
        raise TicketToolError(f"comment exceeds the {MAX_COMMENT_BYTES}-byte limit")
    _require_ticket(ticket_id, db_path)
    comment_id = db.insert_ticket_comment(ticket_id, caller.label, body, db_path)
    return {"ticket_id": ticket_id, "comment_id": comment_id}


def _update_ticket(args: dict[str, Any], db_path: Path) -> dict[str, Any]:
    if "state" in args:
        raise TicketToolError(
            "update_ticket cannot change state; state moves only through human review or link_ticket_task"
        )
    ticket_id = _req(args, "ticket_id")
    priority = _str_arg(args, "priority")
    severity = _str_arg(args, "severity")
    if priority is not None and priority not in _PRIORITIES:
        raise TicketToolError(f"priority must be one of: {', '.join(_PRIORITIES)}")
    if severity is not None and severity not in _SEVERITIES:
        raise TicketToolError(f"severity must be one of: {', '.join(_SEVERITIES)}")
    _require_ticket(ticket_id, db_path)
    db.update_ticket_fields(
        ticket_id,
        priority=priority,
        severity=severity,
        labels=_labels_arg(args),
        db_path=db_path,
    )
    return _with_project(_require_ticket(ticket_id, db_path), db_path)


def _link_ticket_task(args: dict[str, Any], db_path: Path) -> dict[str, Any]:
    ticket_id = _req(args, "ticket_id")
    task_id = _req(args, "grain_task_id")
    if not _TASK_ID.fullmatch(task_id):
        raise TicketToolError("grain_task_id must look like TASK-0001 (TASK- and at least 4 digits)")
    ticket = _require_ticket(ticket_id, db_path)
    if str(ticket["state"]) != State.TODO.value:
        raise TicketToolError(f"ticket {ticket_id} is {ticket['state']}; only a todo ticket can be linked to a task")
    db.advance_ticket(ticket_id, State.IN_PROGRESS, db_path)
    db.set_ticket_grain_task_id(ticket_id, task_id, db_path)
    return {"ticket_id": ticket_id, "grain_task_id": task_id, "state": State.IN_PROGRESS.value}


def _list_projects(db_path: Path) -> dict[str, Any]:
    return {"projects": [{"id": p["id"], "name": p["name"]} for p in db.list_projects(db_path)]}


def call_ticket_tool(
    name: str,
    caller: KeyMatch,
    args: dict[str, Any],
    *,
    db_path: Path,
    public_url: str,
) -> dict[str, Any]:
    """Dispatch one tool call. Raises TicketToolError for anything refused or invalid."""
    if caller.kind != "client":
        raise TicketToolError("ticket tools require a client key")
    if not isinstance(args, dict):
        raise TicketToolError("arguments must be an object")
    try:
        if name == "file_ticket":
            return _file_ticket(caller, args, db_path, public_url)
        if name == "report_issue":
            return _report_issue(caller, args, db_path, public_url)
        if name == "list_tickets":
            return _list_tickets(args, db_path)
        if name == "get_ticket":
            return _get_ticket(args, db_path, public_url)
        if name == "comment_ticket":
            return _comment_ticket(caller, args, db_path)
        if name == "update_ticket":
            return _update_ticket(args, db_path)
        if name == "link_ticket_task":
            return _link_ticket_task(args, db_path)
        if name == "list_projects":
            return _list_projects(db_path)
    except StoreError as exc:
        raise TicketToolError(str(exc)) from exc
    raise TicketToolError(f"unknown tool {name!r}")
