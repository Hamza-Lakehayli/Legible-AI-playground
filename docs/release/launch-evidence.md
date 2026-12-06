# Legible Free release evidence

## Candidate baseline

- Public review and rollout prerequisites: [production-readiness plan](../plans/production-readiness.md).
- Branch `plan/production-readiness`, based on runtime/web `ead5352`. The separate agent-integrations branch is outside this release. The prior production revisions are documented in the release handoff; this baseline does not identify what is currently serving.
- Fresh loopback PostgreSQL 16 `legible_test`: `python migrate.py` applied runtime `000`–`006`; `pnpm db:migrate` applied the web migrations. No production database was used.
- Baseline: `python -m pytest tests -q` passed 110; `pnpm test` passed 115, both with DB integration enabled and no skips. `pnpm lint`, `pnpm build`, and `pnpm check:homepage-css` passed. Build used seed content because the disposable offerings table was empty.
