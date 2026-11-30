# Phase 3 — Browser, editor, setup and dependencies

Type: BUG · Entry point: [plan index](repository-review-remediation.md)

### T12: Make stream retries and explicit admissions distinguishable
- Implements: R5. Depends on: T4, T7. Risk: high.
- Files: `web/lib/run-client.ts`, `web/lib/run-stream.ts` (new), `web/tests/run-client.test.ts`.
- Implement a typed stream driver in `run-stream.ts` and move fetch, frame parsing, and retry orchestration out of the hook. Take injected fetch/token acquisition, abort signal, and event/error callbacks. Carry the last successfully applied sequence across reconnects; parse across chunk boundaries. Retry network errors, EOF without `stream.end`, and transient token errors with abortable backoff capped at five seconds. Invalidate the cached token and refresh on 401 once per failed authorization sequence; treat repeated 401 and stable 403/404 as recovery outcomes, not endless retries. Honor `stream.end` terminal status from T7 for older runs without a terminal event. Cancel reader and retry waits on abort. Keep fatal handling separate from run-creation uncertainty. In `createRun`, map T4’s explicit capacity error to an ordinary retryable rejection; retain uncertainty for unclassified 5xx, dropped or malformed success responses, and never repeat POST automatically.
- Check: `cd web; pnpm test tests/run-client.test.ts`; use fake responses/timers for failed token refresh then success, duplicate replay, aborted backoff, terminal EOF, 401 refresh, 403/404, capacity vs unknown 5xx, and one POST maximum.
- Fallback: keep the current SSE parsing strategy behind a separately exported pure parser if splitting connection and parsing introduces chunk-order regressions; preserve the same driver contract and tests.
- Commit: `Recover interrupted event streams without repeating run creation`.

### T13: Recover stale saved runs in the Playground UI
- Implements: R5. Depends on: T12. Risk: high.
- Files: `web/components/console/use-run-session.ts`, `web/components/builder/flow/run-dock.tsx`, `web/scripts/verify-review-run-recovery.mjs` (new).
- Wire the driver into mount resume and new-run watch. For terminal `stream.end` without a terminal event, apply status before clearing the saved pointer. Preserve transient saved pointers; on definitively inaccessible runs, show the error and a **Dismiss saved run** action that aborts the watch, removes only that matching pointer, and resets approval, cursor, busy state and run state. For stale/invalid JSON clear the malformed pointer with a readable message. Abort on unmount and prevent older requests from updating state or storage for a newer run. Retain author-only Code restoration and separate last-source storage. Keep timeout/uncertain creation guidance to check Dashboard → Runs.
- Check: `cd web; pnpm test; pnpm lint; pnpm build` (run sequentially). Set `NEXT_PUBLIC_RUNTIME_URL=http://127.0.0.1:3001` in the build environment for the browser fixture, then run `pnpm start --hostname 127.0.0.1 --port 3001`. Invoke the new standalone Playwright Page function through the existing Playwright MCP; pattern: `scripts/verify-builder.mjs` entry function, not its older UI selectors. Intercept `/healthz`, `/api/playground/token`, and `/runs` on the local origin. Cover retry after transient token failure, reload with an active run, inaccessible run dismissal, terminal fallback, and count POSTs. No real provider traffic.
- Fallback: use Chrome DevTools for the isolated-browser recovery flow with a local fixture server if Playwright route interception is unavailable; keep driver tests and record which browser assertions were exercised.
- Commit: `Let the browser recover or dismiss an inaccessible saved run`.

### T14: Apply deterministic routing rules in the runtime
- Implements: R6. Depends on: T11. Risk: low.
- Files: `runtime/app/builder.py`, `runtime/tests/test_builder.py`.
- In `validate_graph` reject duplicate edge IDs, zero or multiple outgoing edges from Start/Agent/LLM/Tool, and any outgoing edge from End. Normalize decision labels for matching with trim and lowercase on both configured and edge labels, using `yes`/`no` for blank configured values. A Decision needs a label for each possible outcome or one `default` fallback; reject repeated normalized labels, unlabeled branches, and unknown decision modes. For `always`, validate only the true route. Retain reachable-graph checks, bounded loops, and last output through Decision. Use the same normalization for execution and validation.
- Update `test_workflow_step_budget_fails_cleanly`: its current Start fan-out becomes invalid. Route Start to a `contains` Decision with a true edge to the LLM that returns the matching text and loops back to the Decision, and a false edge to End.
- Check: `cd runtime; python -m pytest tests/test_builder.py tests/test_workflow_source.py -q`; exercise padded labels, default, duplicate normalized labels, disconnected and multiply connected nodes, and branch execution from a copied workflow.
- Commit: `Validate deterministic graph routing before execution`.

### T15: Match the canvas validator to the runtime
- Implements: R6. Depends on: T14. Risk: low.
- Files: `web/lib/builder/schema.ts`, `web/tests/builder.test.ts`.
- Add the same validation rules and defaults to `validateWorkflowDetails`, keeping per-node error messages. Keep legacy drafts/imports readable and editable; apply the new rules when deciding whether they can run, not while restoring them. Cap runtime-bound node/edge counts to the runtime maxima (40/80) through validation; leave the editing format readable. Mirror the focused T14 cases.
- Check: `cd web; pnpm test tests/builder.test.ts tests/builder-editing.test.ts tests/workflow-switching.test.ts`; verify invalid graphs disable Run and valid labels including whitespace/default remain runnable.
- Commit: `Match canvas validation to runtime routing`.

### T16: Save the active draft before leaving
- Implements: R7. Depends on: T0. Risk: high.
- Files: `web/components/builder/flow-app.tsx`, `web/components/builder/use-workflow-persistence.ts` (new), `web/scripts/verify-review-builder.mjs` (new).
- Extract draft autosave and explicit Save coordination to the hook, reusing `store.ts` and `persistWorkflowTransition`. Debounce routine writes as before. Keep the latest committed graph in the hook; flush it on client navigation/unmount and `pagehide`, with a synchronous flush on Back to site. Skip initial template persistence until draft hydration resolves. Cancel or replace the outgoing timer when a switch/import makes another graph active, so no late flush can overwrite its destination. Explicit Save must successfully write the active draft and saved entry before showing success; if the second write fails, the active draft stays recoverable and the UI reports failure. Handle access-denied storage using the existing boolean write API.
- Check: `cd web; pnpm test; pnpm lint; pnpm build`. On `pnpm start --port 3001`, run the new Page function through Playwright MCP with isolated storage. Rename then immediately reload; rename then immediately navigate to Back to site and reopen; switch after an edit and reload; click Save after an edit then immediately reload. Assert the correct graph and name on each reopen and no Saved badge after simulated failed writes.
- Fallback: if cleanup ordering can overwrite a switched draft, write the post-commit graph synchronously on each graph change and remove the timer. Recheck pointer-drag performance (positions commit on drop) and the same persistence checks.
- Commit: `Preserve the active workflow draft through navigation and Save`.

### T17: Make the node picker keyboard operable
- Implements: R8. Depends on: T16. Risk: low.
- Files: `web/components/builder/flow/node-picker.tsx`, `web/components/builder/flow-app.tsx`, `web/components/builder/flow/edge.tsx`.
- Capture the actual opening button (`event.currentTarget`) before moving focus; pass it through the existing edge callback too. Keep first-item focus on open. Add roving focus with wrapping Arrow Up/Down and Home/End; preserve native Enter/Space activation. Escape closes and returns focus to the opener. On selection, restore focus to the connected trigger or fall back to Add node if insertion removed the edge. Tab/Shift+Tab dismiss and continue normal navigation from the trigger rather than walking the menu or falling to the document body. Outside pointer dismissal keeps the user’s clicked focus. Expose `aria-haspopup="menu"` on both triggers and keep their accessible names.
- Check: `cd web; pnpm lint; pnpm build`; run `pnpm start --port 3001`. In an isolated Chrome DevTools or Playwright session at desktop and 390 px, focus each trigger, press Enter to open, then Arrow Down, Arrow Up, End and Home; confirm focused item changes and wraps. Press Escape and confirm focus returns to that trigger. Reopen, Tab and Shift+Tab in separate checks, and verify focus continues outside the menu from the trigger. Finally use Enter on an edge-menu item and assert focus returns to Add node after removal of the original edge.
- Commit: `Support keyboard navigation and focus restoration in the node picker`.

### T18: Make offering JSON-LD safe in an HTML script
- Implements: R9. Depends on: T0. Risk: low.
- Files: `web/app/(marketing)/offerings/[slug]/page.tsx`, `web/lib/json-ld.ts` (new), `web/tests/json-ld.test.ts` (new).
- Serialize the JSON-LD with `JSON.stringify` and replace every literal `<` with the JSON Unicode escape `\\u003c` before using the existing script sink. Keep offering fields and schema values unchanged. Use a harmless string containing HTML delimiters in the test, assert no literal `<` remains, and parse the string back to the identical object.
- Check: `cd web; pnpm test tests/json-ld.test.ts; pnpm build`; normal offering pages still generate and the JSON round-trips.
- Commit: `Escape stored offering text in JSON-LD scripts`.

### T19: Track a usable web environment template
- Implements: R10. Depends on: T0. Risk: low.
- Files: `web/.gitignore`, `web/.env.example` (new), `README.md`.
- Add `!.env.example` directly after `.env*`. Keep local env and private keys ignored. Template: commented examples for `DATABASE_URL`, `AUTH_SECRET`, `NEXT_PUBLIC_SITE_URL`, `NEXT_PUBLIC_RUNTIME_URL`, `RUNTIME_TOKEN_PRIVATE_KEY`; explicit `PLAYGROUND_LIVE_RUNS_ENABLED=false`. Leave optional URLs commented rather than set to empty strings. Root README must distinguish public preview with seed data from configured credentials/live runs and state that a local Auth.js secret must be generated; never commit a working shared secret.
- Check: from root run `git check-ignore -q web/.env.local` (exit 0) and `git check-ignore -q web/.env.example` (exit 1). In a disposable checkout, copy the example to `.env.local`, configure a disposable generated auth secret without displaying it, and build/render a public route without a database.
- Commit: `Track the web environment template and setup paths`.

### T20: Document the hosted run and recovery contract
- Implements: R10. Depends on: T1, T11, T19. Risk: low.
- Files: `web/README.md`, `runtime/README.md`, `runtime/.env.example`.
- Document `PLAYGROUND_LIVE_RUNS_ENABLED`, paired keys, `AUTH_SECRET`, exact runtime URL/CORS origin, disposable integration configuration, and `MAX_ACTIVE_RUNS` (8 by default; waiting uses a slot). Record UTC quota behavior and 429/explicit capacity 503. Replace stale notes claiming every waiting run is failed on restart; explain durable workflow vs legacy/standalone recovery, the source GET, draining old workers before rollout, and safe rollback expectations. Label dashboard approvals/billing as roadmap surfaces rather than live operational controls.
- Check: `git diff --check` from root. Compare documented variables against `web/lib/env.ts`, the token route, and `runtime/app/config.py`; run the documented migrations and integration commands against the disposable setup from T1.
- Commit: `Document live-run setup and durable recovery`.

### T21: Remove the existing lint warning
- Implements: R11. Depends on: T0. Risk: low.
- Files: `web/lib/db/schema.ts`.
- Remove the unused `pgTable` import only.
- Check: `cd web; pnpm lint`; zero warnings.
- Commit: `Remove the unused database schema import`.

### T22: Resolve the development esbuild advisory
- Implements: R11. Depends on: T0. Risk: high.
- Files: `web/package.json`, `web/pnpm-workspace.yaml`, `web/pnpm-lock.yaml`.
- Run `pnpm audit --json` and confirm GHSA-67mh-4wv8-2f99 is still reported. Prefer the smallest compatible `drizzle-kit` upgrade that removes the affected `@esbuild-kit` path. Keep this separate from the lint dependency upgrade. Regenerate the lockfile with pnpm 12.11.2.
- Check: `cd web; pnpm install --frozen-lockfile; pnpm audit --json; pnpm test; pnpm build`. On disposable Postgres also run `pnpm db:migrate` and verify it still works with the locked dependencies. Confirm the named advisory is absent from the JSON; other findings are tracked separately.
- Fallback: use a dependency-path-scoped override for patched esbuild (`>=0.25.0`) only if migration and build checks pass. If no compatible route exists, keep the original lockfile, record both tried versions and the exact blocker in progress, and do not mark the advisory fixed.
- Commit: `Remove vulnerable esbuild from database tooling` if a fix passes.

### T23: Resolve the development minimatch advisory
- Implements: R11. Depends on: T21. Risk: high. Attempt after T22, including when T22 is blocked.
- Files: `web/package.json`, `web/pnpm-workspace.yaml`, `web/pnpm-lock.yaml`.
- Run `pnpm audit --json` and confirm GHSA-g3hv-75wg-m249 is still reported. Prefer the smallest compatible update to the parent lint packages that resolves the affected minimatch paths. Keep `next` and `eslint-config-next` compatible with the app’s pinned release; avoid unrelated upgrades. Regenerate the lockfile with pnpm 12.11.2.
- Check: `cd web; pnpm install --frozen-lockfile; pnpm audit --json; pnpm audit --prod; pnpm lint; pnpm test; pnpm build`. Confirm the named advisory is absent and production audit remains clean.
- Fallback: test a path-scoped override to patched minimatch (`>=11.0.1`) only on affected dependency paths, preserving its public API and passing lint/build. If no compatible route exists, retain the last working lockfile, record the versions and exact blocker, and leave the advisory explicitly open in the handoff.
- Commit: `Remove vulnerable minimatch from lint tooling` if a fix passes.
