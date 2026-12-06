# Runtime — FastAPI data plane

Runs agents, evaluates tool policies, and streams run events over SSE.
Owns the `runtime` Postgres schema; never reads `web` (spec: two schemas,
one writer each).

## Run

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt      # Windows
.venv\Scripts\uvicorn app.main:app --reload --port 8000
```

Health: `GET /healthz`

## Endpoints

- `POST /runs` — starts a governed-agent or builder workflow run with a signed Ed25519 bearer token and JSON input. An optional UUID `request_id` is scoped to the workspace and author. An identical retry returns the original run and its current status without using quota again; changed input with the same ID returns `409`.
- `GET /run-requests/{request_id}` — author-only lookup of an admitted request. Returns only the run ID and status, with `Cache-Control: private, no-store`.
- `GET /runs/{id}/events` — persisted SSE stream, resumable with `Last-Event-ID`
- `GET /runs/{id}/source` — immutable Python and workflow configuration when available; author-only, read-only, `no-store`
- `POST /approvals/{id}` — resolve a workspace-scoped approval (`approved`, `edited` with validated arguments, or `rejected`)

The runtime persists runs, ordered events, and approval state in the `runtime`
schema. The governed agent calls the configured NVIDIA-compatible chat
completion endpoint and can invoke only the seeded `orders.lookup` and
`orders.refund` mock tools. The standalone demo asks before a refund; builder
runs apply the configured mock-tool approval policy. Tools never access external systems.
The seeded order's note contains a prompt-injection attempt; tool output is
treated as untrusted, and the refund policy still requires human approval.
## Admission and restart behavior

- Free workspaces admit 10 hosted runs per calendar week, resetting Monday at
  00:00 UTC. Verified Pro keeps 60 per UTC day. Existing admissions in the
  applicable period count after a plan change, even if they later failed.
  Quota returns `429` and seconds to the applicable reset in `Retry-After`.
- `MAX_ACTIVE_RUNS` defaults to `8` (allowed range `1–100`) across the runtime
  database. `MAX_ACTIVE_RUNS_PER_WORKSPACE` defaults to `2`, with a minimum of
  `1` and an effective maximum of `MAX_ACTIVE_RUNS`. Queued, running and waiting
  runs count until terminal. Capacity
  returns `503`, `detail.code: "run_capacity"`, and a short `Retry-After`.
  Rejected starts use neither quota nor a run row.
- For the three-run pilot set `MAX_ACTIVE_RUNS=3` and
  `MAX_ACTIVE_RUNS_PER_WORKSPACE=3` on the staging runtime. Keep the application
  defaults elsewhere. These are shared database limits, so another instance
  does not create another set of slots. The admission tests cover the pilot
  with one workspace and with separate workspaces.
- SSE allows up to 32 open streams globally and 4 per workspace, including
  terminal replay. Connections renew a 45-second database lease; disconnect
  releases it. At capacity, the endpoint returns `503` and `Retry-After: 5`.
  Reconnecting with `Last-Event-ID` continues from the last processed event.
- The JSON byte caps are 512 KiB for run starts and 8 KiB for approval decisions;
  over-limit requests return `413`. Hosted workflows validate node configuration
  and tool arguments before persistence, retain only referenced agent specs, and
  require explicit `auto` to skip approval on a direct tool node. Omitted policy is `ask`.
- Hosted workflow approvals persist their permission request and continuation
  together. Restart preserves the same pending approval. Startup and a periodic
  scan handle recorded decisions and overdue waits. A conditional claim prevents
  two workers from recording or applying the same tool result.
- Standalone agent approvals and legacy waits without checkpoints cannot be
  resumed after their worker is gone. An expired worker lease causes interrupted
  work to fail closed; a different process's startup leaves live leases alone.
  If a worker is lost after committing a tool result, later uncheckpointed steps
  may fail without replaying that result or those steps.

During a rollout from a runtime without durable waits, drain and stop the old
workers before starting the new runtime against the same database. Old workers
can fail durable waits on startup. Apply the additive migrations first and
coordinate the matching web release. Before replacing the runtime with a
different code revision or model configuration, stop new admissions and
drain all live work, including durable approval waits. A saved source export
represents the engine and settings at run start; a checkpoint can recover
after a restart of that same release.

## Configuration

- `DATABASE_URL` — runtime-role Postgres connection string; apply migrations with `python migrate.py`.
- `RUNTIME_TOKEN_PUBLIC_KEY` — base64url-encoded raw Ed25519 public key. The private key belongs only in the web app.
- `NVIDIA_API_KEY` — model credential, held only by this service.
- `NVIDIA_BASE_URL` / `NVIDIA_MODEL` — optional endpoint and model overrides.
- `ALLOWED_ORIGIN` — exact web origin allowed by CORS (default `http://localhost:3000`).
- `MAX_ACTIVE_RUNS` — shared capacity (default 8).
- `MAX_ACTIVE_RUNS_PER_WORKSPACE` — workspace capacity (default 2).

The web app needs a generated `AUTH_SECRET`, the corresponding
`RUNTIME_TOKEN_PRIVATE_KEY` PEM, a browser-reachable `NEXT_PUBLIC_RUNTIME_URL`,
and `PLAYGROUND_LIVE_RUNS_ENABLED=true`. See [web setup](../web/README.md).
Missing database or model configuration produces an explicit error.

## Tests

```bash
.venv\Scripts\python -m pytest tests -q
```

For database integration, use a disposable PostgreSQL 16 database named
`legible_test`. Point `DATABASE_URL` and `LEGIBLE_TEST_DATABASE_URL` at that
database, run `python migrate.py` from `runtime/`, then `pnpm db:migrate` from
`web/` using the same `DATABASE_URL`. Run the runtime test command above and
`pnpm test` from `web/` with `REQUIRE_TEST_DATABASE=1`. A regular run without
these variables skips database integration cases; CI requires them.

### Three-run pilot verification

On an idle disposable `legible_test` DB on `127.0.0.1`, set `DATABASE_URL` and
run `python scripts/verify_three_runs.py --fixture`. The harness starts one
loopback runtime instance and a delayed provider. It runs ten batches for each
topology and verifies overlap, streaming, approval/reconnect, idempotent
retry, and overflow. Use `--port` if loopback port 8017 is occupied.

For an authorized real-provider check, run against a separate loopback staging
runtime or a local tunnel to isolated staging. Set
`LEGIBLE_AUTHORIZE_PROVIDER_SMOKE=true`; put JSON arrays of three fresh signed
staging tokens in `LEGIBLE_SMOKE_SHARED_TOKENS` (same workspace, the same token
can be reused) and `LEGIBLE_SMOKE_SPLIT_TOKENS` (three workspaces), out of shell
history and repo files. Run `python scripts/verify_three_runs.py --provider-smoke
--port 8017`. This runs one batch per topology and captures model-step windows,
not upstream request timestamps. Correlate operator-side upstream, host and DB
metrics for staging sign-off. Never point either check at production.

## Migrations

```bash
.venv\Scripts\python migrate.py    # applies migrations/*.sql, needs DATABASE_URL
```
## Model-request resilience

`MODEL_REQUEST_BUDGET_SECONDS` defaults to 300 and bounds the combined wall time
of a primary request and at most one fallback attempt. Requests are cancelled on
expiry; tool execution is never retried by this mechanism. Human approval waits
are outside this request budget (existing run/approval limits still apply).
When a fallback is configured, the primary can use at most half of this budget,
so a stalled primary leaves time for the fallback. With no fallback, the primary
can use the full budget.
In the hosted Playground, a request still in progress after 60 seconds prompts
the run author. They can cancel the run or add five minutes once per model
request. Without a decision, the request continues to its original deadline.
Cancelling stops the in-flight request and the remaining steps; earlier,
completed steps are not undone.

`FALLBACK_MODEL` is optional and unset by default. Configure only a model supporting
the same tools; a smaller model may behave differently. Only 429, 5xx, network
errors, request timeouts, and unusable completion responses are eligible, and
only with budget remaining. Trace
events record attempted models, safe failure reasons and the serving model.

The web run dock checks `/healthz` before minting a token. An unreachable service
may be offline, misconfigured, or cold-starting; the UI does not guess which.
Manual connection retries do not create runs. If a creation response is lost,
the browser uses the read-only request lookup and never automatically repeats
`POST /runs`. If lookup cannot confirm admission, check Dashboard → Runs before
starting again.

## Hosted guardrails and paid Python

Apply `008_workspace_guardrails.sql` before starting this runtime revision.
Admission pins a workspace policy. Supported emails and international phones
are masked in prose by default; matching structured fields, card patterns
and recognized secrets are blocked. Optional strict workspace settings
apply to new runs. Local exports embed their pinned policy; historical
snapshots and other historical data were not rewritten.

Use the matching web release. `GET /runs/{id}/source` now requires a
server-issued, run-specific source grant; existing run tokens cannot
retrieve Python. The browser receives a source availability marker over SSE
and requests bytes from the authenticated web route on demand. See the
[rollout gates and detection limits](../docs/release/agent-guardrails.md).

## Hosted model spend and draining

Apply runtime migrations through `010_hosted_budget_anomalies.sql` before running this revision.
Hosted workers reserve each primary/fallback attempt in `runtime.hosted_model_attempts`.
Local exported Python uses the recipient's model account and does not use this ledger.
Set `HOSTED_RUN_BUDGET_MICROUSD`, `HOSTED_WORKSPACE_MONTH_BUDGET_MICROUSD`, and
`HOSTED_GLOBAL_MONTH_BUDGET_MICROUSD` to operator-approved positive amounts
(one USD = 1,000,000 microdollars). Default zero means no hosted model dispatch.
`HOSTED_MODEL_RATES` is a JSON object keyed by exact configured model ID; each
entry takes `input_microusd_per_million`, `output_microusd_per_million`,
`max_billable_input_tokens`, and `max_billable_output_tokens`. The token bounds
must cover the provider's full billed usage including hidden overhead and
reasoning. Configure only endpoints whose currency and billing formula match
these limits and whose usage fields are authoritative. Use the same limits on
all instances. If actual usage is absent or an attempt times out, its upper
bound stays held in the UTC month of reservation. Do not clear holds without
provider reconciliation. Either known usage counter exceeding its ceiling
pauses billing and admissions. `runtime.hosted_budget_anomalies` identifies the
attempt and records the ceilings, rates, high-water observed counters, and
overflow flags. A flagged attempt counts at its original full hold even if it
had already settled. Reconcile against provider records before reopening
admissions; never remove a hold just to make the ledger balance. A paid
provider-side account limit is an independent backstop.

Drain new starts through the runtime DB (using an authorized operator role).
Set `runtime.admission_control.accepting=false` in a transaction holding the
same `pg_advisory_xact_lock` as `runtime/app/runs.py::_ADMISSION_LOCK`; this
waits for admissions already being committed. Verify that old request IDs,
approvals, streams and slow-model choices continue while counting nonterminal
runs. Restore `accepting=true` only after rollout checks pass; do not reopen
`billing_safe` without reconciling the billing anomaly. Ordinary `accepting`
drains do not block calls made by workers already admitted.
