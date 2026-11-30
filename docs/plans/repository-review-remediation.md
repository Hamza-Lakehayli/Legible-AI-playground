# Fix the repository review findings

Type: BUG (with release safeguards and focused refactoring)  
Executor: use the `run-plan` skill with **this index**. Progress: `docs/plans/repository-review-remediation.progress.md` (exclude locally).

## Goal and baseline

Make the hosted Playground safe to release: it preserves a pending workflow approval across a restart, honors resource and tool restrictions, and reliably delivers the outcome to the browser. Fix the identified editor, keyboard, HTML output, and setup problems. The original finalization plan remains useful release context; execute this plan instead of running overlapping tasks from that plan in parallel.

Reviewed baseline: `33e2ab4` on `plan/playground-finalization`, clean working tree. Web: 98 passed, 1 skipped; lint passed with an unused `pgTable` import; production build and homepage CSS check passed. Runtime: 38 passed, 3 skipped. Local review had no disposable Postgres or signed-in provider setup. A whitespace-padded decision label failed in the shared executor; Chrome reproduced the picker’s arrow and Escape focus problems. The other required fixes have code-level evidence listed in the phase files. The web production dependency audit was clear; the full audit reported moderate dev-only `esbuild` and `minimatch` advisories.

## Requirements and traceability

| ID | Requirement | Acceptance | Tasks |
|---|---|---|---|
| R1 | Preserve hosted workflow approvals and avoid repeated tool effects across restart or worker competition. | Real Postgres: direct and Agent tools, same approval ID after restart, decision before/after restart, duplicate decision/claim, reject, edited arguments, expiry, and a live worker unaffected by another worker’s startup. | T1, T8–T11 |
| R2 | Enforce the configured agent tool allowlist. | A deterministic provider response naming an unselected tool yields a denial and no tool execution or approval; selected tools and standalone default tools still work. | T2 |
| R3 | Enforce workspace daily quota and runtime-wide concurrency. | Concurrent starts cannot overshoot; quota and capacity rejections are distinct; rejected attempts consume neither quota nor run rows. | T3–T4 |
| R4 | Deliver terminal events reliably and reduce idle database polling. | Forced event/status interleaving still delivers the terminal event; terminal state and event commit together; idle stream reads use one query per poll. | T5–T7 |
| R5 | Recover browser sessions after temporary disconnects and offer recovery when a saved run is inaccessible. | Mocked stream/token sequences cover retry, abort, terminal EOF, inaccessible runs, stale browser pointers, and no repeat POST. | T12–T13 |
| R6 | Align canvas and runtime routing rules. | Padded branch labels route correctly; ambiguous and incomplete wiring is rejected consistently before dispatch. | T14–T15 |
| R7 | Preserve the active draft through immediate reload/navigation and explicit Save. | Browser checks immediate reload, Back to site, reopen, switching, and Save. Failed storage writes never show a success indicator. | T16 |
| R8 | Make both node-picker entry points keyboard operable. | Browser checks arrows, Home/End, Escape, Tab, and focus restoration for toolbar and edge triggers. | T17 |
| R9 | Serialize offering JSON-LD safely for HTML. | Test proves arbitrary stored text stays inside a single JSON-LD script and round-trips unchanged. | T18 |
| R10 | Make local configuration reproducible and run database tests in CI. | Fresh checkout has a secret-free environment template; Postgres CI applies both migration sets and runs integration cases without skips. | T1, T19–T20 |
| R11 | Address the review’s low-priority lint and dependency findings. | Lint is clean; full and production audits are recorded and named advisories are removed or have a verified, documented compatibility blocker. | T21–T23 |

## Execution order

1. [Phase 1 — Baseline and runtime safeguards](repository-review-remediation-1.md): T0–T7.
2. [Phase 2 — Durable workflow approvals](repository-review-remediation-2.md): T8–T11.
3. [Phase 3 — Browser, editor, setup and dependencies](repository-review-remediation-3.md): T12–T23.

Complete independent work if a dependency is blocked; mark affected tasks blocked in progress and never count skipped checks as passes. Each regression task adds its named cases, observes them failing for the stated reason before the fix where practical, and commits the passing fix with its tests. Run commands from the directory stated by each task. Avoid unrelated formatting or changes to generated files.

## Final verification

1. From the repo root, `git diff --check 33e2ab4...HEAD` and `git status --short` must be clean. Use the actual recorded baseline if T0 started from a descendant.
2. From `web/`: `pnpm install --frozen-lockfile`, `pnpm lint`, `pnpm test`, `pnpm build`, `pnpm check:homepage-css`, `pnpm audit --prod`, and `pnpm audit`. With the CI database configuration, no tenant test may skip. Record any remaining audit findings by package, dependency path and advisory.
3. From `runtime/`, with `DATABASE_URL` and `LEGIBLE_TEST_DATABASE_URL` both pointing to a migrated, disposable database named `legible_test`, run `python migrate.py` twice and `python -m pytest tests -q`; expect no skips or expected failures. The second migration run must skip applied files. Never point these tests at a shared or live database.
4. Run the isolated browser checks in T13, T16, and T17 at desktop and 390 px. With a matching web/runtime pair, disposable Postgres and deterministic provider, smoke-test a workflow from Run to approval, resolution, Steps/Output, and Code after refresh. Repeat once with a runtime restart during the wait. Check the copied Python artifact runs locally with its displayed dependencies, the same fixture provider, and no hosted database.
5. Report branch and revision, task checks, remaining advisories, and whether browser, Postgres, and live-provider checks ran. No deployment or hosted-provider sign-off is implicit; leave current production configuration untouched.

## Out of scope

Production deployment, real tool integrations, new providers, billing features, history retention, a cache migration, and a rewrite of the canvas. Keep existing workspace authorization, immutable author-only source, mock tool behavior, and the exported Python’s shared execution logic.
