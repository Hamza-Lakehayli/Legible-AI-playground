# Legible Free release evidence

## Candidate baseline

- Public review and rollout prerequisites: [production-readiness plan](../plans/production-readiness.md).
- Branch `plan/production-readiness`, based on runtime/web `ead5352`. The separate agent-integrations branch is outside this release. The prior production revisions are documented in the release handoff; this baseline does not identify what is currently serving.
- Fresh loopback PostgreSQL 16 `legible_test`: `python migrate.py` applied runtime `000`–`006`; `pnpm db:migrate` applied the web migrations. No production database was used.
- Baseline: `python -m pytest tests -q` passed 110; `pnpm test` passed 115, both with DB integration enabled and no skips. `pnpm lint`, `pnpm build`, and `pnpm check:homepage-css` passed. Build used seed content because the disposable offerings table was empty.

## Three-run pilot (local fixture)

`python scripts/verify_three_runs.py --fixture` exercised one Uvicorn worker with migrated loopback PostgreSQL on Windows and a delayed loopback provider. All 20 batches completed (60 runs). Each batch had three overlapping provider calls and three open streams; the fourth start was rejected with `503` and `Retry-After: 5`, a same-ID retry reused the original run, and an approval resumed with no duplicate effect or event gap while both other runs finished.

| Topology | Completed | Peak in flight at provider | p95 admission | p95 first event |
|---|---:|---:|---:|---:|
| One workspace | 30/30 | 3 | 88 ms | 593 ms |
| Separate workspaces | 30/30 | 3 | 71 ms | 555 ms |

Targets were below 2 s admission and 3 s first event. These results prove concurrency in the application, not capacity at the upstream provider or on the production VM. Provider quotas/errors, sustained host CPU/RAM/credit pressure, and staging DB-pool waits have not been measured. Retain one instance for the next check. If staging is slow, classify model time (including fallback), DB wait and host saturation separately. Consider scale-out only if the host is the repeatable bottleneck after tuning, or if host-failure availability becomes a requirement.

## Local production-build verification

- `python -m pytest tests -q`: 112 passed with disposable PostgreSQL and a separate Python interpreter for exports. `pnpm test`: 115 passed. `pnpm lint`, `pnpm build`, and `pnpm check:homepage-css` passed. Builds exercised both database-seeded offerings and the seed fallback.
- `web/scripts/verify-production-journey.mjs`: passed at 1440 and 390 px. Covers keyboard navigation, consulting bounds, missing example recovery, protected routes, signup back to the edited draft, signed-in execution through the real runtime and database with a loopback model, approval after reconnect, and Output/Usage/Evaluation. Source GET after reload returned the same text; the clipboard API was called with that exact text. Windows clipboard readback may use native CRLF line endings.
- `web/scripts/verify-review-run-recovery.mjs`: the mocked recovery matrix passed separately at both widths. The real-DB Python suite exercises recovery across worker lifecycles; the checkout and real upstream model are not part of these tests.
- A separate signed-in 390 px smoke stopped and restarted the Uvicorn process while the refund was awaiting approval. The same run completed after reconnect, its Code restored after reload, and PostgreSQL recorded one approval request, one resolution, one tool completion and one terminal completion.

To repeat the browser check, migrate and seed a disposable `legible_test` database using both READMEs. In `runtime`, run `python scripts/serve_browser_fixture.py` and start one runtime on `127.0.0.1:8019` with `NVIDIA_BASE_URL=http://127.0.0.1:8018/v1`, a dummy `NVIDIA_API_KEY`, and `ALLOWED_ORIGIN=http://127.0.0.1:3001`. Use a fresh local Ed25519 key pair and auth secret. In `web`, set `NEXT_PUBLIC_RUNTIME_URL=http://127.0.0.1:8019`, `PLAYGROUND_LIVE_RUNS_ENABLED=true`, the web signing key and `DATABASE_URL`; `pnpm build`, then `pnpm start --hostname 127.0.0.1 --port 3001`. Run the two scripts through Playwright against that local build.

## Hosted rollout decision: no-go pending staging

Locally verified application revision: `505b039e474c3dbc30a0702280cdd5dbe12bd015` (web and runtime in the same tree). Subsequent release-record commits are documentation only. No deployment, new load balancer, or live traffic change was made. The editor can be demonstrated without an account in local/preview environments.

| Gate | Status |
|---|---|
| Exact deployment candidate and CI | Local artifact checks passed; no staged artifact or remote CI evidence for this revision. Pin the same revision in web and runtime and record its CI result before the window. |
| Schema and grants | Both migration sets passed locally. `git diff 49bc0d2..505b039 -- runtime/migrations web/drizzle` shows no migration changes in this sequence. No confirmation that `neondb_owner` applied the reviewed production bundle or that both least-privilege app roles can run against it. Validate against actual staging and then production before changing the serving revision. |
| Published content | Both seeded and fallback paths passed locally. Review the published rows on a staging copy; only update the intended rows and refresh the rendered caches in the rollout. Compare all seven slugs from the candidate. |
| Recovery and exports | Local signed-in fixture restart and source/copy passed. Repeat on staged artifacts; exercise slow model wait and terminal Output/Usage/Evaluation with a real authorized provider. |
| Real-provider and host capacity | Not measured in staging. Use the three-run pilot profile (one instance, global and workspace caps 3), record actual upstream overlap/429s/timeouts, resource pressure, DB wait and SSE stability. Keep the current instance count. |
| Restore and rollback | No infrastructure rehearsal performed. The release operator (project owner or designated deployer) owns staging rehearsal and sign-off; the database owner owns the backup/grant evidence. Designate both in the release record before opening the window. |

For a separately authorized rollout:

1. Save the last known-good matching web/runtime artifacts and configuration. Rehearse restoring the database backup on an isolated branch, and verify the earlier artifacts still work with the additive schema. Preserve recorded runs and approvals.
2. Stop **new** admissions while preserving access to streams and pending decisions. Count all `queued`, `running`, and `waiting` rows across workspaces; wait for zero. If the existing environment cannot stop new admissions without interrupting approval access, abort the window and resolve that operational gap first. Do not replace code or change the provider while a run is still active.
3. Switch the runtime, then the matching web build. Run a controlled signed-in smoke only after schema and grant checks. Verify same-run approval/recovery, slow-response actions, terminal result and author-only Code after refresh. Reopen admissions once these checks pass.
4. Observe capacity `503` separately from daily-quota `429`; alert on repeated provider timeout/fallback errors, stalled approvals, SSE reconnect failures and terminal failures. Record alert owner and escalation before rollout. On regression close admissions, drain within the agreed maintenance window, and restore the prior **matching pair**. If draining or validating the schema is impossible, keep admissions closed and surface the blocker rather than forcing a restart across live runs.
