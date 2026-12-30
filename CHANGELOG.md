## [Unreleased]

### Added
- agent ticketing: `/mcp/v1` endpoint (POST, `X-Assay-Key`) with seven ticket tools (file, list, get, comment, update, link to task, list projects)
- ticket comments and store fields, and an Accept action on the dashboard ticket page
- batch split-out: a ticket sharing a task splits from its batch on a failed verification or a reopen
- client keys (`assay key create --kind client --project --daily-ticket-limit`) and named projects (`assay project seed`)
- `ASSAY_PUBLIC_URL` sets the base URL for ticket links
- client setup guide: `docs/agent-ticketing.md`
- `report_issue` ticket tool: search open tickets in all projects by title, description and comments, then append the report as a sighting (after a yes) or file new (CP-009)
- tickets count `sightings`; `source` accepts `app` and `page`

- `/mcp/v1` accepts call tokens from the MCP hub (`Authorization: Bearer`) when `ASSAY_CALL_KEYS_URL` is set; the ticket's reporter is the agent the token names

### Security
- website (`app`) keys can only send reports (`/ingest`, `/ping`); verification tools, `GET /baselines` and `/promotions` refuse them
- no API key of any kind can set, approve or reject a baseline, over `/mcp/v1`, `/mcp/call` or `/baselines/*`; the dashboard and the local `assay baseline` command still can
- `set_baseline`, `approve_baseline` and `reject_baseline` are gone from the agent contract, and MCP tool lists show only what the calling key may use
- a key can no longer replace a stored result, an approved baseline included, by reusing its `verification_id`: `run_verification` and `code_review` refuse the id, and `/ingest` keeps the report under a new one
- a `verification_id` sent to `/ingest` can no longer write files outside the output folder
- `code_review` refuses a `base` or `head` that starts with `-`, which git read as an option that could write files
- each `run_verification` works in a folder of its own, so a run can't overwrite another result's image

### Fixed
- `/ingest` no longer loses a report whose `captured_at` can't be used in a file name

### Changed
- `file_ticket` duplicate hints use full-text matching across all projects and include each match's project

## [0.3.3] — 2026-06-26

### Bug Fixes
- robust GitHub Action install (current Playwright, isolated dir, pinned floor)
- install Assay from local checkout (published version lacks --no-docker)
- use current Playwright (1.44.0 stale for Ubuntu 24.04 libasound2t64)
- install Playwright in isolated tempdir (monorepo workspace:* breaks npm)
- use python -m pip + fuller assay.toml in visual-regression capture
- add skipLibCheck so vitest .d.ts types don't break apex/conclave build

### Chores
- set version to 0.3.2 (match published; merge mis-resolved to 0.3.1)
- re-enable visual-regression PR verify + pin assay-kit==0.3.2 (now installable)
- onboard Scry as its own workspace + create Phase 1 backlog packets; upgrade tooling
- keep visual-regression dispatch-only (blocked: assay-kit warden dep not on PyPI)
- pin assay-kit==0.3.1 (bare install backtracks to a flagless older build)
- use published assay-kit + restore PR-verify trigger (0.3.1 has --no-docker)
- make visual-regression dispatch-only until Assay runs in CI (non-breaking)
- add committed-baseline visual regression (apex/conclave/sovereign)

### Tests
- add visual-regression baselines for apex/conclave/sovereign
- scaffold Vitest + Testing Library for apex, conclave, sovereign

### Documentation
- backlog — Scry->Grain task-packet loop spec (ready to import into Grain)

### Features
- canary health-check (mirror) + LinkedIn profile health default
- wire grain-assay frontend gate + reusable Assay verify workflow
- health/run-log (drift detection) + LinkedIn selectors/login-wall/pipeline
- interactive user-triggered session-capture tool
- private LinkedIn AuthenticatedFetcher adapter (Layer 3 moat)

## [0.3.2] — 2026-06-25

### Chores
- relock for assay vendored-warden dep change (warden out, starlette in)
- sync visual-regression (dispatch-only, warden blocker noted) to main

### Bug Fixes
- vendor warden to make assay-kit pip-installable

## [0.3.1] — 2026-06-25

### Chores
- sync visual-regression workflow (dispatch-only) to main
- add visual-regression workflow to main (enables manual capture + PR verify)

## [0.3.0] — 2026-06-25

### Documentation
- scaffold telemetry-layer planning workspace
- reconcile drifted planning docs to one truth (Phase 28)

### Features
- add cross-document doc-drift checks to docs audit

# Changelog

All notable changes to assay-kit are documented here.

Format: [Keep a Changelog](https://keepachangelog.com/en/1.0.0/)
Versioning: [Semantic Versioning](https://semver.org/)

---

## [0.2.0] — 2026-06-11

### Added
- **`assay init`** — interactive first-run setup wizard; prompts for project name, output directory, port, admin email, and password; writes `assay.toml` and prints the corresponding `.env` block; `--force` flag to overwrite an existing config
- **`AssaySDK.fromEnv()`** — static factory that reads `VITE_ASSAY_API_KEY` / `ASSAY_API_KEY` and `VITE_ASSAY_ENDPOINT` / `ASSAY_ENDPOINT` from environment; works in both Vite/React (import.meta.env) and Node/server contexts
- **`useAssayCapture()` React hook** (`assay-sdk/react`) — wraps `sdk.capture()` with `capturing`, `lastResult`, and `error` state; accepts an optional pre-constructed `sdk` instance or falls back to `AssaySDK.fromEnv()`; exported from `@diwata/assay-sdk/react` subpath
- **`assay key create` improvements** — after creating a key, the CLI now prints a ready-to-run curl test command and an SDK usage snippet so the key can be verified and wired in immediately
- **Framework setup guides** — `docs/setup-vite-react.md` and `docs/setup-nextjs.md` covering env var naming, SDK construction, and hook usage for each framework
- **`/health` endpoint** — lightweight health probe for gateway/compose healthchecks

### Changed
- `assay-sdk` package now exports a `./react` subpath (`dist/esm/react.js` / `dist/cjs/react.js`) alongside the default export; `peerDependencies` adds optional `react >=18`

### Notes
- `Development Status :: 3 - Alpha` retained
- The `useAssayCapture` hook requires React 18+; the core SDK has no React dependency

---

## [0.1.0] — 2026-04-01

Initial public release.

### Included
- `assay serve` — run the Assay HTTP server with SQLite or Postgres backend
- `assay admin set-password` — set or reset the admin password from the CLI
- `assay key create / list / revoke` — API key management for project integrations
- `POST /ingest` — capture endpoint accepting `X-Assay-Key` authenticated payloads
- `AssaySDK({ apiKey, endpoint })` — TypeScript SDK with `sdk.capture()` method
- JWT-based admin authentication
- `assay.toml` project configuration format
