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
