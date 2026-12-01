# Close the remaining Playground release findings

Type: BUG (correctness and security hardening).

Executor: use the `run-plan` skill. Progress: `docs/plans/playground-release-hardening.progress.md` (local Git exclude).

## Requirements

| ID | Requirement | Acceptance check | Source |
|---|---|---|---|
| R1 | Submit the exact graph and input selected when Run is clicked. | A delayed local connection check cannot change the submitted graph; the workflow switcher, New, and cross-workflow import are locked during creation. | Re-review, browser reproduced |
| R2 | Recover a run accepted around navigation or a lost response. | Same scoped request ID returns the same run, without duplicate quota or work. A browser can rediscover it after reload without storing the workflow body or bearer token. | Re-review |
| R3 | Remove the reported Windows development dependency advisory. | Frozen install and Windows lint/test/build pass; `pnpm audit` no longer lists GHSA-ghv9-86vm-4v8m. | Re-review, package audit |
| R4 | Prevent one workspace from holding all global run slots. | With default limits, a third active run in one workspace is declined while another workspace can still start. Waiting counts, and terminal work frees a slot. | Re-review |
| R5 | Bound concurrent event streams without breaking reconnects. | Separate connections respect global and workspace limits; disconnect and lease expiry release capacity; replay still drains through the terminal event. | Re-review |
| R6 | Bound hosted request bodies and validate runtime inputs before persistence. | Request byte cap precedes JSON decoding and reservation; only typed, bounded node config and referenced agents reach snapshots. | Re-review |
| R7 | Treat direct-node approval policy as an explicit enum. | Omitted policy remains `ask`; valid `ask` and explicit `auto` retain their behavior; invalid values fail validation. | Re-review |
| R8 | Rate-limit login, registration, and token issuance at the app boundary. | Shared Postgres counters enforce per-identity and global budgets across processes before credential hashing/verification or signing. | Re-review; app-side control chosen because deployment limits were unverified |

## Context and decisions

Baseline `7d3cf7d` on `plan/repository-review-remediation`. Fresh Postgres 16: runtime 79 passed, web 113 passed; no skips. Lint, build, and homepage CSS passed. Reproduced the submission race with mocked browser requests: Run on the refund graph sent the blank graph after switching during `/healthz`. The runtime already has transactional quota reservation, durable workflow approval recovery, and cursor-based SSE. Preserve all three.

- New migrations are additive. Keep the existing public routes and support older callers that omit a creation ID. Source remains author-only, immutable, and read-only; only mock tools remain available.
- Browser storage holds IDs and timestamps only for run recovery. It does not hold a bearer token, prompt, input, or serialized request. Never automatically issue another POST after reload. Acceptable UX for a request that never reached the server: a visible bounded lookup followed by an explicit dismissal, with a message to check Runs before retrying.
- Stable capacity responses are distinct from ambiguous transport failures. The browser must distinguish an explicit pre-admission rejection from a lost result.
- Keep current versions except the dependency targeted by the Windows advisory. Tests for the security fixes use disposable Postgres, normal fixture traffic, and defensive assertions. Do not use a deployed service or real credentials.

## Tasks

### T0: Record the baseline and prepare disposable Postgres
- Implements: R1–R8 (enabler). Depends on: none. Risk: low.
- Files: this plan, local Git exclude and progress file.
- Confirm `git status --short --branch` and `git rev-parse --short HEAD`. Create or resume `plan/playground-release-hardening` from `7d3cf7d` or a verified descendant; preserve user changes. Commit only this plan if it is untracked. Add the progress filename to the local Git exclude. Provision a loopback-only Postgres 16 database named `legible_test` with fixture credentials. Set `DATABASE_URL` and `LEGIBLE_TEST_DATABASE_URL` for runtime integration, and `DATABASE_URL` and `REQUIRE_TEST_DATABASE=1` for web integration. Follow existing CI service settings.
- Check: from `runtime/`, `python migrate.py` and `python -m pytest tests -q`; from `web/`, `pnpm db:migrate` and `pnpm test`; record results and `pnpm audit --json`. Expect zero integration skips and the reported advisory unless the registry or lockfile has changed.
- Commit: `Document the Playground release hardening plan`.

### T1: Freeze the run request before starting network work
- Implements: R1. Depends on: T0. Risk: low.
- Files: `web/components/console/use-run-session.ts`, `web/components/builder/flow-app.tsx`, `web/scripts/verify-review-run-recovery.mjs`.
- Add a local Playwright case holding the health response while Run is in progress. Confirm on the baseline that switching allows a different graph to reach the mocked POST. In `start`, capture the body synchronously before any await; keep it isolated from later editor changes. Expose a dedicated creation-pending state; combine it with `runActive` for switch, New, template, and cross-workflow import guards. Recheck it after asynchronous file reading using current state, not the handler’s stale closure. Preserve same-workflow Save and existing editing behavior.
- Check: from `web/`, `pnpm test`, `pnpm lint`, `pnpm build`. With `NEXT_PUBLIC_RUNTIME_URL=http://127.0.0.1:3001` set before build and `pnpm start --port 3001`, run the updated Playwright Page function in isolated contexts; assert the original graph/input are posted exactly once and switching is blocked until creation resolves.
- Commit: `Submit the workflow selected when Run was clicked`.

### T2: Persist a scoped creation identifier with each admitted run
- Implements: R2 (server storage). Depends on: T0. Risk: high.
- Files: `runtime/migrations/005_run_request_id.sql`, `runtime/app/runs.py`, `runtime/tests/test_run_admission.py`.
- Add nullable UUID `request_id` and nullable `request_digest` to `runtime.runs`, with a unique partial index on `(workspace_id, user_id, request_id)` and a check requiring both fields together. Accept an optional `request_id` on `StartRunBody`. Calculate SHA-256 over deterministic JSON of the validated request excluding `request_id`; use JSON-mode serialization and sorted keys. For identified requests, acquire the same transaction-level admission lock as normal starts before looking up the ID. Return the original run ID and current status for an identical request; return 409 for a different digest. Only new requests reserve quota, create rows and dispatch after commit. Keep old requests working without IDs. Do not return the digest.
- Check: from `runtime/`, `python migrate.py` and `python -m pytest tests/test_run_admission.py tests/test_runs.py -q` against `legible_test`; concurrent identical requests result in one run, one reservation and one dispatch; conflict and rollback leave counters unchanged; another principal has a separate namespace.
- Fallback: use a mapping table keyed by `(workspace_id, user_id, request_id)` and reserve it inside the same transaction as admission, rolling it back on failure.
- Commit: `Make run admission idempotent by caller request ID`.

### T3: Add authenticated creation lookup
- Implements: R2 (reconciliation API). Depends on: T2. Risk: low.
- Files: `runtime/app/runs.py`, `runtime/tests/test_run_admission.py`.
- Add `GET /run-requests/{request_id}` with a UUID path argument. Use runtime bearer validation and query by workspace ID, author ID and request ID. Return only `run_id` and status, with `Cache-Control: private, no-store`; return 404 for missing or inaccessible IDs. No worker dispatch, usage mutation, or event creation.
- Check: from `runtime/`, `python -m pytest tests/test_run_admission.py -q`; owner receives the existing run; another principal cannot look it up; repeated GETs change no recorded state.
- Commit: `Expose read-only lookup of a caller’s run request`.

### T4: Reconcile pending run creation after navigation
- Implements: R2 (browser). Depends on: T1, T3. Risk: high.
- Files: `web/lib/run-client.ts`, `web/components/console/use-run-session.ts`, `web/scripts/verify-review-run-recovery.mjs`.
- Generate a UUID before creating a run. Save `{ requestId, startedAt }` to a separate session-storage key before the POST; send the ID in the body. If that write fails, show a local-storage error and do not send. Write the existing active-run pointer before clearing the creation pointer; if promotion fails, retain the creation pointer and continue the current watch in memory. On terminal state, clear both matching pointers. If both exist on mount, prefer the active pointer. On mount or uncertain response, reconcile through T3, retry not-found/transient errors with abortable delays up to a 30-second deadline measured from the latest reconciliation attempt, and surface the existing dismissal UI if unresolved or unauthorized. Never repeat POST automatically. On confirmed admission rejection, clear the matching pending pointer; never clear one belonging to a newer attempt. Preserve terminal Code source storage and existing approvals. Extend dismissal for an unresolved creation without assuming a run ID.
- Check: from `web/`, `pnpm test`, `pnpm lint`, `pnpm build`. Run the Playwright fixture on port 3001 at desktop and 390 px: hold the POST response, reload after the fixture records the accepted ID, and confirm GET lookup restores the stream with one POST total. Also cover not found, explicit rejection, unavailable lookup, and storage write failure.
- Fallback: perform reconciliation immediately on mount and expose an explicit **Check for run** action with the same bounded lookup window if background orchestration cannot stay isolated across navigation. Same acceptance, no duplicate POST.
- Commit: `Recover an accepted run after navigation or a lost response`.

### T5: Patch the Windows lint dependency
- Implements: R3. Depends on: T0. Risk: high.
- Files: `web/pnpm-workspace.yaml`, `web/pnpm-lock.yaml`, `web/package.json` only if updating the parent.
- Verify the current advisory with `pnpm audit --json`; `pnpm view cross-spawn@7.1.0 version` returned `7.1.0` during planning. Prefer a compatible ESLint update resolving the patched version; otherwise use a dependency-path-scoped override on the affected ESLint edge. Regenerate with the package manager pinned in `package.json`. Leave the two previous remediation overrides intact.
- Check: on Windows from `web/`, `pnpm install --frozen-lockfile`, `pnpm audit --json`, `pnpm audit --prod`, `pnpm lint`, `pnpm test`, `pnpm build`; named advisory absent and checks green. Record unrelated new advisories separately.
- Fallback: if the parent update conflicts with Next’s lint peer range, keep the current ESLint versions and verify the scoped `cross-spawn` override on Windows and Linux CI.
- Commit: `Use patched cross-spawn in lint tooling`.

### T6: Enforce per-workspace active-run capacity
- Implements: R4. Depends on: T2. Risk: low.
- Files: `runtime/app/config.py`, `runtime/app/runs.py`, `runtime/tests/test_run_admission.py`.
- Add `MAX_ACTIVE_RUNS_PER_WORKSPACE`, default 2, lower bound 1. Its effective value is capped at `MAX_ACTIVE_RUNS`. Count queued/running/waiting for this workspace inside the existing admission lock and transaction, before inserting the run. Use the current explicit `run_capacity` 503 contract so clients distinguish it from an uncertain failure. Retain the global limit and UTC daily quota. Replay of an already accepted request is looked up before either capacity check.
- Check: from `runtime/`, `python -m pytest tests/test_run_admission.py tests/test_run_ownership.py -q` against `legible_test`; parallel valid starts obey both caps, multiple workspaces can start while one waits, and terminal work frees workspace capacity.
- Commit: `Reserve active run capacity fairly across workspaces`.

### T7: Bound open event streams across runtime instances
- Implements: R5. Depends on: T0. Risk: high.
- Files: `runtime/migrations/006_event_stream_leases.sql`, `runtime/app/runs.py`, `runtime/tests/test_stream_capacity.py` (new).
- Add a runtime-owned lease table keyed by UUID with workspace and expiry. Default caps: 32 globally, 4 per workspace. Authorize the run before reserving. Serialize admission with a dedicated transaction advisory lock; discard expired leases and count active leases before inserting a lease with a 45-second expiry. Renew at intervals no longer than 15 seconds; a conditional renewal must never revive an expired lease. Do not hold a pool connection while waiting/yielding. Check the lease deadline before sending a batch and after returning from slow sends; stop the old stream rather than continuing without capacity. Release it on normal closure, disconnect and cancellation, with expiry covering abrupt process loss. Return explicit 503 with `Retry-After: 5`; SSE reconnect keeps its cursor. Preserve one query per idle event poll apart from renewal, and ensure cleanup on exceptions before returning the stream. Apply the cap to terminal-history streams too.
- Check: from `runtime/`, `python migrate.py` and `python -m pytest tests/test_run_admission.py tests/test_runs.py tests/test_stream_capacity.py -q`; real Postgres cases exercise limits, normal and expired release, and two concurrent admissions. Existing terminal drain and author-only snapshot tests stay green. `cd web; pnpm test tests/run-client.test.ts` confirms retryable service errors keep the cursor.
- Fallback: use a small fixed set of numbered lease slots and lock available rows to reserve capacity, retaining the same expiry, per-workspace limit, and contract. Do not reserve connections from the five-connection run-event pool.
- Commit: `Cap runtime event stream concurrency with expiring leases`.

### T8: Bound runtime request bodies before decoding
- Implements: R6 (byte limit). Depends on: T2. Risk: low.
- Files: `runtime/app/runs.py`, `runtime/tests/test_runs.py`.
- Read `POST /runs` through a cumulative byte cap of 512 KiB using streamed chunks before decoding JSON. Apply the same mechanism with an 8 KiB cap to `POST /approvals/{id}` by moving approval body validation behind bearer validation and bounded decoding. Preserve the existing typed body validators, validation statuses, and response shapes on ordinary errors; return 413 for excess bytes. Treat `Content-Length` as an early exit only. Expose both request schemas in OpenAPI if manual parsing removes them. Map malformed encoding, malformed JSON, and excessive nesting to validation errors without saving a run or approval decision.
- Check: from `runtime/`, `python -m pytest tests/test_runs.py tests/test_run_admission.py -q`; tests cover valid JSON split across chunks, ordinary over-limit fixture bodies, 413 for declared and actual sizes, no reservations when validation rejects, and valid edits.
- Commit: `Bound runtime JSON requests before parsing`.

### T9: Validate hosted node configuration and retain referenced agents only
- Implements: R6, R7. Depends on: T8. Risk: high.
- Files: `runtime/app/builder.py`, `runtime/app/runs.py`, `runtime/tests/test_builder.py`.
- Add a hosted-admission-only normalization function in `builder.py`. For new runs: Start/End accept empty config; Agent requires bounded `agentId` and optional input up to 4,000 chars; LLM requires a nonblank prompt up to 4,000 chars; Tool requires a curated tool, validated `arguments` using its existing tool schema, and `approval` strictly `ask|auto` defaulting to `ask`; Decision accepts the existing enum and bounded `value`/labels matching the web schema. Reject unknown executable config fields. Bound the `agents` map to 40 and keys to 64 chars, allow at most the curated number of distinct tools per agent, and discard agent specs not referenced by any Agent node before checkpointing/exporting. Have `_invoke_tool_node` enforce the enum defensively for prior snapshots and local code. Keep existing checkpoint v1 decoding and graph validator compatible with previously accepted configurations; do not apply admission-only normalization to old continuations or persisted source. Keep request digests based on the same parsed fields as T2, before normalization. Return an existing matching run before applying the stricter admission-only rules; a parseable retry for an accepted request stays idempotent after the upgrade.
- Check: from `runtime/`, `python -m pytest tests/test_builder.py tests/test_workflow_source.py tests/test_workflow_recovery.py -q`; valid ask/auto behavior, invalid policy rejected, and no unreferenced agent in generated source. Existing checkpoints restart and copied scripts still work. From `web/`, `pnpm test tests/builder.test.ts` checks the regular editor mapping.
- Fallback: use an explicit per-kind config validator and copied normalized dict rather than changing `GraphNode.config` to a discriminated model. Keep the hosted boundary and legacy reader separate.
- Commit: `Validate hosted workflow configuration before persistence`.

### T10: Add a shared web admission limiter
- Implements: R8 (storage and limiter). Depends on: T0. Risk: high.
- Files: `web/lib/db/schema.ts`, `web/lib/auth-rate-limit.ts` (new), generated migration bundle in `web/drizzle/`, `web/tests/auth-rate-limit.test.ts` (new).
- Add a web-owned counter keyed by operation, subject, and a database-clock window. Reserve a global and an identity counter atomically in a transaction with consistent global-then-identity order; a rejected reservation consumes neither. Use a ten-minute window: login 10 per normalized email / 300 global; registration 5 per normalized email / 100 global; minting 30 per authenticated user / 600 global. Store an HMAC of the normalized email using the existing server auth secret, never raw emails. Bound the length before hashing. Store only server-derived IDs for minting. Use no forwarded IP headers in app policy. Remove expired rows in bounded batches after successful reservations or via an isolated scheduled cleanup; ensure indexed time-based cleanup. Fail closed on limiter errors and return a typed retry delay for handlers.
- Check: from `web/`, `pnpm db:generate`, `pnpm db:migrate`, and `pnpm test tests/auth-rate-limit.test.ts` against `legible_test` with `REQUIRE_TEST_DATABASE=1`; database cases assert reservations across independent callers, both budgets, independent operations, cleanup and next-window recovery. Ensure a repeat generation produces no new migration.
- Fallback: use operation-scoped transaction advisory locks plus a single SQL reservation statement with two conditional counter updates. Same limits and rollback semantics; no process-local fallback for hosted mode.
- Commit: `Add shared database limits for web authentication entry points`.

### T11: Wire limits into the public auth entry points
- Implements: R8. Depends on: T10. Risk: low.
- Files: `web/lib/auth.ts`, `web/actions/auth.ts`, `web/app/api/playground/token/route.ts`.
- In credentials `authorize`, validate bounded credentials and reserve before lookup/Argon2 verification; denied sign-ins use the ordinary invalid-login response. Register after schema parsing and before duplicate query/hash with the normalized email; return a structured generic temporary limit message without disclosing whether an account exists. Mint after session validation but before workspace queries/signing, with 429 and `Retry-After` on denial and 503 on limiter failure. Add `Cache-Control: private, no-store` to successful token responses. Preserve disabled-live behavior, auth redirects, and session-workspace verification.
- Check: from `web/`, `pnpm test tests/auth-rate-limit.test.ts`, `pnpm lint`, `pnpm build`. Use a disposable local browser/DB with ordinary fixture accounts to verify normal login/registration and token minting; designate a fixture whose limiter state is already at threshold to verify the denied response and no newly created records. Confirm the token route does not return a bearer on denial.
- Commit: `Apply shared limits before hashing credentials or minting tokens`.

### T12: Document defaults and verify the release candidate
- Implements: R1–R8 (handoff and verification). Depends on: T4–T9, T11. Risk: low.
- Files: `web/README.md`, `runtime/README.md`, local progress file.
- Document newly enforced limits and their scopes, `MAX_ACTIVE_RUNS_PER_WORKSPACE`, create/reconcile behavior, and fixture setup. Record how failures are surfaced and the separate role of hosting-edge limits. Keep live-provider sign-off and deployment outside this task. Record exact revision and verification outcomes.
- Check: complete the final verification list below and run `git diff --check` against the recorded baseline.
- Commit: `Document Playground release safeguards and verification`.

## Final verification and traceability

1. **R1, R2:** Run `web/scripts/verify-review-run-recovery.mjs` through Playwright on the local production build at desktop and 390 px, with mocked runtime endpoints. Run the real Postgres admission and recovery suites separately.
2. **R3:** From `web/`, `pnpm install --frozen-lockfile`, `pnpm audit`, `pnpm audit --prod`, `pnpm lint`, `pnpm test`, `pnpm build`, `pnpm check:homepage-css`. Zero test skips with disposable Postgres. Audit failures must be called out individually.
3. **R4–R7:** From `runtime/`, apply `python migrate.py` twice, then `python -m pytest tests -q`. Zero skips or expected failures with `LEGIBLE_TEST_DATABASE_URL` set; second migration run skips all applied files. Confirm existing source export suite also runs with no database.
4. **R8:** From `web/`, `pnpm db:migrate` and `pnpm test tests/auth-rate-limit.test.ts` with the required disposable DB, then run the local auth checks in T11. The existing Postgres CI job must exercise the new limiter cases with no skips.
5. Run `git status --short --branch` and `git diff --check` from the repo root. Report verified local/remote checks separately. Do not mark blocked dependent tasks complete; continue independent tasks first.

## Out of scope

Production deployment, hosted provider calls, real tool integrations, Python upgrades without a finding, billing changes, and redesign of workflows or dashboards.
