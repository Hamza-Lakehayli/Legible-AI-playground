# Phase 1 — Baseline and runtime safeguards

Type: BUG · Entry point: [plan index](repository-review-remediation.md)

### T0: Record the baseline
- Implements: R1–R11 (enabler). Depends on: none. Risk: low.
- Files: local Git exclude, local progress file.
- From the repo root, record `git status --short --branch` and `git rev-parse HEAD`. If the current branch is still at the review commit plus this plan, create `plan/repository-review-remediation` from it; otherwise confirm the current revision is a descendant of `33e2ab4` and record any pre-existing fixes. Resume the named branch if it already exists. Preserve any user changes; use a separate worktree off the recorded commit if they prevent a clean baseline. If the plan files are untracked, commit only the four plan files before implementation. Add the progress filename to the local Git exclude (`git rev-parse --git-path info/exclude` locates it).
- Check: run `pnpm test`, `pnpm lint`, `pnpm build`, `pnpm check:homepage-css` from `web/`, and `python -m pytest tests -q` from `runtime/`. Record actual commands, versions and outcomes in progress.
- Commit: `Document the repository review remediation plan` if untracked; otherwise record the baseline SHA as the checkpoint.

### T1: Run database-backed regression tests in CI
- Implements: R1, R10. Depends on: T0. Risk: high.
- Files: `.github/workflows/ci.yml`, `runtime/tests/test_workflow_recovery.py`, `web/tests/cross-tenant.test.ts`.
- Add a Linux integration job with a Postgres 16 service, database `legible_test`, fixture-only credentials, and a `pg_isready` health check. Use Node 22, the pnpm version pinned in `web/package.json`, Python 3.13, `pnpm install --frozen-lockfile` and `python -m pip install -r requirements.txt`. Apply `python migrate.py` from `runtime/` and `pnpm db:migrate` from `web/` with `DATABASE_URL`. Run full web/runtime suites with the same URL, also setting `LEGIBLE_TEST_DATABASE_URL` for runtime. Make the web test’s missing-DB skip a failure when `REQUIRE_TEST_DATABASE=1` (integration job only). Have the integration job inspect pytest JUnit XML to reject actual integration skips; until T11 allow only the two existing strict xfails with the expected reason. Refuse non-`legible_test` databases for the web integration test before it writes. Keep existing fast jobs and add `pnpm check:homepage-css` after the web build.
- Check: CI integration job reaches actual tenant and checkpoint assertions. Locally with disposable Postgres, from `web/` run `pnpm test tests/cross-tenant.test.ts`; from `runtime/` run `python -m pytest tests/test_workflow_checkpoints.py tests/test_workflow_recovery.py -q -rXs`; expect tenant cases and checkpoint test to pass, and two expected failures only.
- Fallback: use a Postgres 16 container on an authorized test runner and run the same commands against it. If local Docker is unavailable, use CI evidence; never substitute SQLite or turn a skip into a pass.
- Commit: `Exercise runtime and tenant isolation against Postgres`.

### T2: Enforce the selected tool allowlist
- Implements: R2. Depends on: T0. Risk: low.
- Files: `runtime/app/demos/governed_agent.py`, `runtime/tests/test_builder.py`.
- In `_agent_loop`, derive allowed canonical IDs from `tool_schemas` when supplied, including an empty set for `[]`; use `_TOOLS` when schemas are `None`. Check the resolved ID before argument validation, approval, or dispatch. For a denied call, emit the existing `tool.denied` shape, append a safe tool response with the original call ID, and let the bounded loop continue. Keep each enabled tool’s existing policy and the global validator for arguments. Exercise both an empty and a nonempty selection and preserve standalone defaults.
- Check: `cd runtime; python -m pytest tests/test_builder.py tests/test_runs.py tests/test_workflow_source.py -q`; new cases assert no `tool.requested`, `approval.required`, or `tool.completed` for the denied call.
- Commit: `Enforce agent tool permissions at execution`.

### T3: Define admission settings and signed limit handling
- Implements: R3 (enabler). Depends on: T0. Risk: low.
- Files: `runtime/app/config.py`, `runtime/app/runs.py`, `runtime/tests/test_runs.py`.
- Add `max_active_runs` with default 8 and validation `1..100`. Add a run-start-only limit reader for `limits.runs_per_day`: true integer (not bool), 1–60 inclusive. A signed legacy token with the `limits` key absent gets the free default 15; a malformed present value rejects with 403. Do not enforce this claim on existing-run reads or approval resolution. Keep Next.js as the source of Free and Pro values, currently 15 and 60.
- Check: `cd runtime; python -m pytest tests/test_runs.py -q`; cover missing, malformed, and valid claims.
- Commit: `Validate signed run limits for admission`.

### T4: Reserve quota and capacity atomically
- Implements: R3. Depends on: T1, T3. Risk: high.
- Files: `runtime/app/runs.py`, `runtime/migrations/003_run_admission.sql`, `runtime/tests/test_run_admission.py`.
- In `start_run`, validate payload first, then start one Postgres transaction. Serialize start admissions across runtime instances with a named transaction advisory lock using a stable constant, check the count of queued/running/waiting runs against `max_active_runs`, and reserve a workspace run in `runtime.usage_daily` using a conditional upsert with a UTC day derived from the database clock. Backfill the current UTC day from existing run rows in the additive migration and add a partial active-status index. Insert the queued run and `run.started` in that same transaction using `_insert_event`; dispatch only after commit. Return 429 with time to the next UTC day for quota and 503 with a short `Retry-After` for capacity. Give capacity rejections a stable machine-readable code so the client can distinguish an explicit pre-admission rejection from an ambiguous 5xx; keep `detail` usable by existing callers. Includes waiting in the cap until the run is terminal. Count accepted attempts even if the model later fails. No retry of run creation.
- Check: `cd runtime; python -m pytest tests/test_run_admission.py tests/test_runs.py -q` against `legible_test`. Assert parallel workspace requests respect their limits, multiple workspaces respect shared capacity, terminal transitions free capacity, and a forced insert/event failure rolls back usage and the run together. Mock worker dispatch; drive real admission transactions.
- Fallback: add a singleton admission row in the same migration and `SELECT ... FOR UPDATE` it for admission serialization if advisory locks are unsupported by the host’s DB connection mode. Keep the same acceptance tests.
- Commit: `Reserve run quota and capacity in Postgres`.

### T5: Add an atomic terminal transition for standalone runs
- Implements: R4. Depends on: T2, T4. Risk: high.
- Files: `runtime/app/runs.py`, `runtime/app/demos/governed_agent.py`, `runtime/tests/test_runs.py`.
- Add `finish_run` in `runs.py`: lock the run, skip if already terminal, insert exactly one matching terminal event and set status, `ended_at`, and supplied usage in one transaction. Pass the callback to the standalone agent, replacing separate terminal writes for completion, rejection, expiry, timeout and `_run_worker` failure. Keep existing event names and payloads. Refactor startup failure to use the same transaction-local invariant and lock the run before touching approvals. Preserve local export isolation: shared code receives a callback, never imports `runs.py`. Keep double finalization idempotent.
- Check: `cd runtime; python -m pytest tests/test_runs.py tests/test_model_requests.py tests/test_workflow_source.py -q`; verify duplicate finalization and event-write failure do not create contradictory terminal state.
- Fallback: implement the atomic operation as a single Postgres statement combining the conditional update and event insert after the per-run lock. The callback and observed contract remain the same.
- Commit: `Commit standalone run outcomes with their terminal events`.

### T6: Use atomic completion for builder runs
- Implements: R4. Depends on: T5. Risk: low.
- Files: `runtime/app/runs.py`, `runtime/app/builder.py`, `runtime/tests/test_builder.py`.
- Pass the terminal callback through `_run_builder_worker` to `execute_agent_spec` and `execute_workflow`. Route success, rejection, expiry, limits and error outcomes through it. For the copied launcher, preserve the existing callback-free mode and emit the terminal outcome locally; it must not use Postgres. Do not catch a failed terminal transaction and invent success or write a contradictory event.
- Check: `cd runtime; python -m pytest tests/test_builder.py tests/test_workflow_source.py tests/test_runs.py -q`; expect one terminal event in hosted cases and original local script exit statuses.
- Commit: `Commit builder run outcomes with their terminal events`.

### T7: Drain streams from one database snapshot
- Implements: R4. Depends on: T6. Risk: high.
- Files: `runtime/app/runs.py`, `runtime/tests/test_runs.py`.
- Replace separate event/status reads in each `run_events` poll with one statement returning the run status and an ordered batch of up to 100 events after the cursor (including a status-only row when there are none). Advance the cursor for filtered author-only events but never emit them to other workspace members. Drain every batch before `stream.end`. New runs must deliver a terminal event before closure; retain compatibility for older terminal rows without an event by returning terminal status in `stream.end` after confirming the cursor is drained (T12 consumes it). Keep reconnect IDs and workspace checks. Use 0.5-second idle polling with keep-alive comments at most once every 15 seconds; do not hold a connection across sleeps or stream yields.
- Check: `cd runtime; python -m pytest tests/test_runs.py -q`; cover empty poll adjacent to commit, multi-batch drain, end-of-stream resume, author-only source, and one database read per idle poll.
- Fallback: use a read-only repeatable-read transaction for the old pair of queries first to prove the race is fixed, then use a single SQL statement with a lateral join to meet the query-count check.
- Commit: `Deliver complete terminal event streams from consistent reads`.
