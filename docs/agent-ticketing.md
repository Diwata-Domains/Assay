# Agent ticketing: client setup

Agents (Claude Code, Codex, DAEMON) file and follow tickets in Assay over one endpoint,
`POST /mcp/v1`. The URL is `https://assay.diwata.domains/mcp/v1`. Auth is the `X-Assay-Key`
header. Only POST is served.

Which key you need:

- A **client** key is required for the 7 ticket tools: `file_ticket`, `list_tickets`,
  `get_ticket`, `comment_ticket`, `update_ticket`, `link_ticket_task`, `list_projects`.
- A **client** or **service** key works for the 6 verification tools (`run_verification`,
  `code_review`, `get_report`, `get_status`, `list_runs`, `list_baselines`).

A website (**app**) key gets no tools at all; it can only send reports. No key can set, approve or
reject a baseline: a person does that in the dashboard or with the local CLI. `tools/list` shows
only the tools the calling key may use.

Keys are never committed. Keep them in SOPS or the macOS keychain, and refer to them below
as `$ASSAY_CLAUDE_KEY`, `$ASSAY_CODEX_KEY` and `$ASSAY_DAEMON_KEY`.

## 1. Seed projects

Tickets belong to a named project. Seed the directory names once (idempotent; prints
`name id created|existing`).

**Hosted (production).** The server reads its store from inside the container
(`/data/store.db`, config `/etc/assay/assay.toml`, service `assay` in
`products/assay/deploy/docker-compose.yml`), so seed there:

```bash
cd products/assay/deploy
docker compose exec assay assay --config /etc/assay/assay.toml project seed <name> [<name> ...]
```

**Local only** (a dev checkout; writes `~/.assay/`, never the hosted store):

```bash
cd products/assay
uv run assay project seed <name> [<name> ...]
```

## 2. Create one client key per agent

Each client gets its own key, so revoking one cuts off that client only. The key prints once;
store it immediately.

**Hosted (production).** Keys live in `/data/keys.json` inside the container, so create
them there:

```bash
cd products/assay/deploy
docker compose exec assay assay --config /etc/assay/assay.toml key create --name claude-code --kind client
docker compose exec assay assay --config /etc/assay/assay.toml key create --name codex --kind client
docker compose exec assay assay --config /etc/assay/assay.toml key create --name daemon --kind client
```

**Local only** (writes `~/.assay/keys.json`; a key made this way does NOT work against the
hosted server):

```bash
cd products/assay
uv run assay key create --name claude-code --kind client
```

Client keys are not project-bound (`--project` is refused for `--kind client`); agents name the
project on each `file_ticket` call. Optional: `--daily-ticket-limit N`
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

DAEMON's skills are `file_assay_ticket`, `list_assay_tickets`, `report_assay_issue` and
`comment_assay_ticket`.

## What agents can and cannot do

Agents can report issues, file, list, read, comment on, and update tickets, link a ticket to a
Grain task, and list projects. They cannot propose-close, confirm-close, cancel or reopen a ticket over
MCP. Propose-close and confirm-close are human actions on the dashboard ticket page, as are
Accept, cancel and reopen. `update_ticket` changes only priority, severity and labels; it
cannot change state.

### Ticket lifecycle

Call `list_tickets` before filing. `file_ticket` also returns `possible_duplicates` (open
tickets in any project that match its title and description, each with its project) as a
non-blocking hint; the ticket is filed regardless.

### Reporting issues from chat

When a person reports a problem in a chat, agents use `report_issue` in two calls:

1. **Search.** Call with `report` (the person's words), and optionally a `title`,
   `search_terms` (rewordings: "sign in", "login", "auth") and `context`
   (`app`, `url`, `page`, `session`, `commit`). This call writes nothing. It returns up to five
   open tickets from all projects, best first, each with its project, sightings, a relative
   `score`, where it matched (`title`, `description` or `comment`) and a snippet.
2. **Ask, then act.** Show the closest match ("Looks like ASSAY-42 in conclave, add to it?").
   - On a yes, call again with `append_to=<id>`. The report becomes a comment headed
     `Reported again (sighting N) by <client> · app <app> · <url>` and the ticket's `sightings`
     goes up by one. Done and canceled tickets take no new reports: file a new one.
   - On a no, or with no match, call again with `file_new=true` and a `title`. The project is
     `project` if given, else `context.app` if it names a project, else unassigned.

Matching is full-text (stemmed) over titles, descriptions and comments; the agent decides
whether a candidate is really the same issue. A plain `comment_ticket` never adds a sighting.

triage -> (human **Accept**) -> todo -> (agent `link_ticket_task`) -> in_progress ->
verification -> in_review -> (human confirm-close) -> done

Filed tickets sit in triage until a human presses **Accept** on the dashboard ticket page.
Accept moves the ticket to todo, which is what lets an agent call `link_ticket_task`. Accept
does not close anything: closing is propose-close then a human confirm-close. Cancel and
reopen are also human actions.

Ticket links in responses point at `ASSAY_PUBLIC_URL` (default
`https://assay.diwata.domains`).

## Batch rules

Several tickets may share one Grain task (`link_ticket_task` accepts a task that already has
tickets). Verification is per ticket: a verdict advances only the ticket it names
(`source_ticket_id`), never its batchmates.

- PASS on an `in_progress` ticket moves that ticket to `in_review`.
- FAIL on an `in_progress` ticket that shares its task with other live tickets removes it from
  the task and returns it to `todo`. The others are untouched.
- Reopening an `in_review` or `done` ticket that shares its task does the same: it loses the
  task and returns to `todo`.
- A ticket alone on its task keeps the task: FAIL holds it at `in_progress`, and reopen
  returns it to `in_progress`, so Grain resumes the same task.
- Canceled tickets do not count as batchmates, so a ticket whose only batchmate was canceled
  is alone.

In other words a ticket does not split into a new batch: it leaves the task and must be
linked to a task again.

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
