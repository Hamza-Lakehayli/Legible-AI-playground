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
