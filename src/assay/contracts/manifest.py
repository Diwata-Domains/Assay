# SPDX-FileCopyrightText: 2024-2026 Shaznay Sison
# SPDX-License-Identifier: AGPL-3.0-only

"""Machine-readable agent contract — the single source of truth for the agent surface.

This manifest describes every tool an agent can call to drive the verification loop
headlessly, the JSON Schema for each tool's input, and the HTTP endpoints that back them.
The MCP server (`/mcp/tools`, `/mcp/manifest`) serves the tools the calling key may use, so an
agent never has to guess the contract. Keep this in sync with `src/assay/api/service.py`.
"""

from __future__ import annotations

from typing import Any, Optional

CONTRACT_VERSION = "1"

_PROJECT_KEY_FIELD = {
    "type": "string",
    "description": "Identifier for the project / store namespace (informational).",
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "run_verification",
        "description": (
            "Trigger a REAL visual-regression verification run against a target URL. Drives the"
            " Playwright runner, persists a result packet, and diffs against the URL's baseline"
            " when one exists. Returns the verification_id, outcome, packet_path, and diff."
        ),
        "http": {"method": "POST", "path": "/mcp/call", "tool": "run_verification"},
        "input_schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "URL to verify (e.g. https://app.example.com).",
                },
                "project_key": _PROJECT_KEY_FIELD,
                "suite": {"type": "string", "description": "Suite name (metadata)."},
                "task_id": {
                    "type": "string",
                    "description": "Grain TASK-#### this run verifies. Optional.",
                },
                "verification_id": {
                    "type": "string",
                    "description": "Grain-issued VERIFY-XXXX-NNN ID. Generated if omitted.",
                },
                "no_docker": {
                    "type": "boolean",
                    "description": "Run Playwright directly via Node instead of Docker.",
                },
                "threshold": {
                    "type": "number",
                    "description": "Regression threshold as percent of changed pixels.",
                },
            },
            "required": ["target"],
        },
    },
    {
        "name": "code_review",
        "description": (
            "Run adversarial / multi-agent AI CODE REVIEW over a diff (NOT a URL). Drives the"
            " proposer/critic/judge runner, maps the verdict to a packet outcome"
            " (approved->pass, needs_fix->fail, inconclusive), persists a schema-valid packet,"
            " and returns {verdict, outcome, verification_id, status}. Provide a pre-gathered"
            " 'diff', or 'repo' + 'base'/'head' git refs."
        ),
        "http": {"method": "POST", "path": "/mcp/call", "tool": "code_review"},
        "input_schema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Path to the git repo (default '.')."},
                "base": {"type": "string", "description": "Base git ref of the diff to review."},
                "head": {"type": "string", "description": "Head git ref of the diff to review."},
                "diff": {
                    "type": "string",
                    "description": "Pre-gathered unified diff text (alternative to base/head).",
                },
                "task_id": {
                    "type": "string",
                    "description": "Grain TASK-#### this review verifies. Optional.",
                },
                "verification_id": {
                    "type": "string",
                    "description": "Grain-issued VERIFY-XXXX-NNN ID. Generated if omitted.",
                },
            },
        },
    },
    {
        "name": "get_report",
        "description": (
            "Fetch the structured report for a verification_id from the store: outcome,"
            " summary, diff stats, artifact paths, baseline/review status."
        ),
        "http": {"method": "POST", "path": "/mcp/call", "tool": "get_report"},
        "input_schema": {
            "type": "object",
            "properties": {
                "verification_id": {
                    "type": "string",
                    "description": "The verification_id returned by run_verification.",
                }
            },
            "required": ["verification_id"],
        },
    },
    {
        "name": "get_status",
        "description": (
            "Poll a verification_id for completion. Returns status=complete with the outcome"
            " once the packet is in the store, or status=pending if not found yet."
        ),
        "http": {"method": "POST", "path": "/mcp/call", "tool": "get_status"},
        "input_schema": {
            "type": "object",
            "properties": {
                "verification_id": {
                    "type": "string",
                    "description": "The verification_id to poll.",
                }
            },
            "required": ["verification_id"],
        },
    },
    {
        "name": "list_runs",
        "description": (
            "List run summaries from the store, optionally filtered by task_id or outcome."
            " Use this to enumerate every verification tied to a Grain task."
        ),
        "http": {"method": "POST", "path": "/mcp/call", "tool": "list_runs"},
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Filter by Grain TASK-####."},
                "outcome": {
                    "type": "string",
                    "enum": ["pass", "fail", "inconclusive"],
                    "description": "Filter by outcome.",
                },
            },
        },
    },
    {
        "name": "list_baselines",
        "description": "List every set baseline as {url, verification_id} pairs.",
        "http": {"method": "POST", "path": "/mcp/call", "tool": "list_baselines"},
        "input_schema": {"type": "object", "properties": {}},
    },
]

ENDPOINTS: list[dict[str, Any]] = [
    {
        "method": "POST",
        "path": "/ingest",
        "auth": "X-Assay-Key",
        "description": "Submit a captured screenshot payload. JSON Schema: sdk_ingest.schema.json.",
        "schema": "sdk_ingest.schema.json",
    },
    {
        "method": "GET",
        "path": "/status/{verification_id}",
        "auth": "none",
        "description": "Poll a verification by id; returns complete + outcome or not_found.",
    },
    {
        "method": "GET",
        "path": "/mcp/tools",
        "auth": "X-Assay-Key",
        "description": "List the agent tools and their input schemas.",
    },
    {
        "method": "GET",
        "path": "/mcp/manifest",
        "auth": "X-Assay-Key",
        "description": "Full machine-readable agent contract (this manifest).",
    },
    {
        "method": "POST",
        "path": "/mcp/call",
        "auth": "X-Assay-Key",
        "description": "Invoke a tool by name with a JSON input object.",
    },
    {
        "method": "GET",
        "path": "/baselines",
        "auth": "X-Assay-Key",
        "description": "List set baselines as JSON.",
    },
]


def build_manifest(tools: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:  # noqa: UP007
    """Return the agent contract manifest, listing ``tools`` when given, else every tool."""
    return {
        "contract_version": CONTRACT_VERSION,
        "service": "assay",
        "description": (
            "Agent-usable verification surface for Assay. Agents drive the full loop via the CLI,"
            " POST /ingest (JSON Schema sdk_ingest.schema.json), or these MCP tools — NOT the"
            " browser SDK."
        ),
        "auth": {
            "header": "X-Assay-Key",
            "note": (
                "All /mcp/* and /baselines endpoints require a valid API key. app keys can only"
                " send reports (/ingest). No key can set, approve or reject a baseline: a person"
                " does that in the dashboard or with the local CLI."
            ),
        },
        "tools": TOOLS if tools is None else tools,
        "endpoints": ENDPOINTS,
        "payload_schema": "assay_payload.schema.json",
    }
