# Agent ticketing: client setup

Agents (Claude Code, Codex, DAEMON) file and follow tickets in Assay over one endpoint,
`POST /mcp/v1`. The URL is `https://assay.diwata.domains/mcp/v1`. Auth is the `X-Assay-Key`
header. Only POST is served.

Two kinds of key matter:

- A **client** key is required for the 7 ticket tools: `file_ticket`, `list_tickets`,
  `get_ticket`, `comment_ticket`, `update_ticket`, `link_ticket_task`, `list_projects`.
- Any valid key works for the 9 verification tools.

Keys are never committed. Keep them in SOPS or the macOS keychain, and refer to them below
as `$ASSAY_CLAUDE_KEY`, `$ASSAY_CODEX_KEY` and `$ASSAY_DAEMON_KEY`.

## 1. Seed projects

Tickets belong to a named project. Seed the directory names once (idempotent; prints
`name id created|existing`):

```bash
cd products/assay
uv run assay project seed <name> [<name> ...]
```

## 2. Create one client key per agent

Each client gets its own key, so revoking one cuts off that client only. The key prints once;
store it immediately.

```bash
uv run assay key create --name claude-code --kind client
uv run assay key create --name codex --kind client
uv run assay key create --name daemon --kind client
```

Optional: `--project <id-or-name>` binds a key to one project, and `--daily-ticket-limit N`
caps tickets per rolling 24 hours (default 50; `file_ticket` returns a `rate limit` error past it). `--format json` is available for scripting.

## 3. Wire up each client

### Claude Code

```bash
claude mcp add --transport http --scope user assay \
  https://assay.diwata.domains/mcp/v1 \
  --header "X-Assay-Key: $ASSAY_CLAUDE_KEY"
```

`--scope user` makes it available in every project. Check with `claude mcp list`.

### Codex

Add to `~/.codex/config.toml`. Prefer `env_http_headers` so the key stays out of the file;
export `ASSAY_CODEX_KEY` in the environment Codex launches from.

```toml
[mcp_servers.assay]
url = "https://assay.diwata.domains/mcp/v1"
env_http_headers = { "X-Assay-Key" = "ASSAY_CODEX_KEY" }
```

(`http_headers = { "X-Assay-Key" = "..." }` also exists but writes the literal key into
the file; avoid it.) The keys `url`, `http_headers` and `env_http_headers` are present in the
installed Codex 0.177.4 binary, but `codex mcp add` has no flag for custom headers, so the
exact TOML shape above was not exercised end to end. Confirm against `codex mcp --help` and
`codex mcp list` after adding it.

### DAEMON

Set in DAEMON's environment (the code appends `/mcp/v1` itself, so give the base URL):

```bash
DAEMON_ASSAY_URL=https://assay.diwata.domains
DAEMON_ASSAY_KEY=<the daemon client key, from SOPS or keychain>
```

DAEMON's skills are `file_assay_ticket` and `list_assay_tickets`.

## What agents can and cannot do

Agents can file, list, read, comment on, and update tickets, link a ticket to a Grain task,
and list projects. They cannot close, cancel or reopen a ticket. `update_ticket` changes only
priority, severity and labels; it cannot change state.

### Ticket lifecycle

Call `list_tickets` before filing. `file_ticket` also returns `possible_duplicates` (open
tickets in the same project with similar titles) as a non-blocking hint; the ticket is filed
regardless.

triage -> (human **Accept**) -> todo -> (agent `link_ticket_task`) -> in_progress ->
verification -> in_review -> (human confirm-close) -> done

Filed tickets sit in triage until a human presses **Accept** on the dashboard ticket page.
Accept moves the ticket to todo, which is what lets an agent call `link_ticket_task`. Accept
does not close anything: closing is propose-close then a human confirm-close. Cancel and
reopen are also human actions.

Ticket links in responses point at `ASSAY_PUBLIC_URL` (default
`https://assay.diwata.domains`).

## Batch split-out rule

Tickets that share a Grain task are verified together as a batch. If the batch's verification
fails, or one ticket in it is reopened, that ticket splits out into its own batch so the rest
are not held back or re-verified.

## Local test loop

Run a scratch Assay that cannot touch real data. There are no per-path env vars; the DB and
key store come from config (`[store] db`, `[keys] store`), and `--config` / `ASSAY_CONFIG`
selects the file.

```bash
mkdir -p /tmp/assay-scratch && cd /tmp/assay-scratch
cat > assay.toml <<'TOML'
[store]
db = "/tmp/assay-scratch/store.db"

[keys]
store = "/tmp/assay-scratch/keys.json"
TOML

export ASSAY_CONFIG=/tmp/assay-scratch/assay.toml
export ASSAY_PUBLIC_URL=http://127.0.0.1:8000

cd <repo>/products/assay
uv run assay project seed demo
uv run assay key create --name scratch --kind client --format json   # copy the key
uv run assay serve --port 8000                                       # 127.0.0.1 by default
```

Then point a client at `http://127.0.0.1:8000/mcp/v1` with that scratch key (for example
`claude mcp add --transport http --scope local assay-scratch http://127.0.0.1:8000/mcp/v1 --header "X-Assay-Key: $SCRATCH_KEY"`),
file a ticket, and watch it in the dashboard. Delete `/tmp/assay-scratch` afterward.

## Status

The hosted deploy is a founder `workflow_dispatch`, and creating the real keys and adding
the client config above is the founder's step. CP-008
(`docs/working/change_proposals.md`) is proposed and gates the canonical `data_contracts.md` edit.
