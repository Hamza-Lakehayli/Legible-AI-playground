# Wave A review fixes

Type: BUG · Baseline: `1f31ee7` (`plan/legible-ai-multi-provider-byok`).
Executor: use `run-plan` with this **entry file**. The task definitions are in [Phase 1: runtime](wave-a-review-fixes-1.md) and [Phase 2: workflow, usage and verification](wave-a-review-fixes-2.md). Use their global task IDs in **one** untracked `docs/plans/wave-a-review-fixes.progress.md`. Execute both phases; this file is not a request to write another plan.

## Goal and requirements

Close all eight findings from the implementation review before merge. Acceptance is observable at the normal admission, provider, workflow-import, run-history and approval-resume entry points. All new provider traffic in verification goes to mocks or loopback. “Approved” below means operator-configured fixture approval, not authorization for a live account.

| ID | Requirement (source: review unless noted) | Verified by |
|---|---|---|
| R1 | Hosted Auto cannot use a billable secondary without independent operator opt-in. Explicit and BYOK selections stay single-route. | T1/T4: zero-primary failure with paid secondary produces zero paid calls by default; opt-in allows one separately reserved attempt. |
| R2 | Persist portable workflow funding intent, never a credential binding. Changing/importing workflows invalidates previous BYOK consent; reload never changes the payer. | T10–T12/T16: storage, export/import, graph switch and browser run-body assertions. |
| R3 | Provider refusal, filtered content and wrong serving identity are terminal. Do not issue another model/tool call for that response. | T1/T5: classified result, one transport attempt, no tool effect; eligible network failure still falls back once. |
| R4 | Replacement and disconnect are ordered against credential use through outbound handoff for inference **and** connection tests. | T6–T8: database-backed, barrier-controlled tests for both orderings, cancellation, unrelated connections and approval restart. |
| R5 | Enforce signed funding modes for every new admission. Only an absent legacy claim gets hosted-only compatibility. | T1/T2: both grant directions, malformed/absent claims, legacy path and same-ID readback. |
| R6 | Bad static hosted pricing/limits/credentials do not appear as runnable or consume a run. Mutable capacity and spend remain reserved atomically at dispatch. | T1/T3: catalogue, allowance, admission, no ledger increment and concurrent reservation checks. |
| R7 | A provider 429 suppresses dispatches in the affected account scope until the retry time; admission and availability reflect it without changing payer. | T9a–T9d/T16: independent scopes, restart, expiry, typed terminal error, failed attempt held and no immediate reattempt. |
| R8 | Missing usage is unknown; mixed coverage produces labelled subtotals, including after fallback or approval restart. Preserve real zero and old artifacts. | T13a–T15c/T16: durable attempts, terminal event, Usage tab, history and compatibility fixtures. |
| R9 | Preserve author-only paid source, guardrails, UTC quotas, wait/cancel, approval and replay semantics; no live operations. **Derived:** these are existing release invariants. | T0/T16: baseline and final gates below. |

## Investigation and decisions

The review reran 162 runtime and 122 web tests with PostgreSQL; lint/build/CSS passed. It confirmed in memory that `pin_selection` both binds a paid secondary by default and accepts a BYOK-only grant for hosted mode. The remaining findings are supported by the exact control-flow paths in the phase files. Existing browser tests use newly created workflows/accounts; existing restart coverage revokes *before* resumed authorization rather than between authorization and send. Existing happy-path coverage is necessary but insufficient.

- Fix this branch's Wave A contracts. Do not start Wave B/C, checkout, general proxying, live provider testing or deployment. Do not change quotas, provider terms or real environment settings. Do not touch the untracked business strategy or rewrite the imported BYOK plan.
- Retain a compatible additive schema and safe errors. Do not put secrets, internal grants, raw vendor bodies, connection bindings or Python into public traces. Do not add a new application dependency.
- Every check below is local. For T1 commit the failing tests on the work branch only, identifying expected failures; this is the one deliberate red checkpoint. For subsequent tasks pass the targeted check, record remaining known reds, and commit just that slice. On a blocked dependency continue independent tasks. No push, merge or deployment.

## Command conventions for both phases (PowerShell)

From the repository root initialize the following in each fresh shell:

```powershell
$root = (Get-Location).Path
$tmp = "$env:LOCALAPPDATA/Temp/opencode"
$py = "$tmp/legible-framework/Scripts/python.exe"
$env:LEGIBLE_EXPORT_PYTHON = "$tmp/legible-export-clean/Scripts/python.exe"
$env:LEGIBLE_TEST_DATABASE_URL = 'postgresql://postgres@127.0.0.1:55438/legible_test'
$env:DATABASE_URL = $env:LEGIBLE_TEST_DATABASE_URL
$env:REQUIRE_TEST_DATABASE = '1'
function RT { Push-Location "$root/runtime"; try { & $py -m pytest @args; if ($LASTEXITCODE) { throw "pytest failed" } } finally { Pop-Location } }
function WEB { Push-Location "$root/web"; try { pnpm @args; if ($LASTEXITCODE) { throw "web command failed" } } finally { Pop-Location } }
```

`RT` and `WEB` below expand to those commands. Never substitute a non-loopback database or an ordinary developer database. Use `runtime/migrate.py` and `WEB db:migrate` against the named disposable DB before DB tests. Verify DB tests do not skip for missing configuration. Use the existing fixture setup in [`docs/release/multi-provider-byok.md`](../release/multi-provider-byok.md) for browser checks: separate DB `55437/legible_test`, runtime `8019`, browser app `3001`, matching disposable signing keys, build-time public URL and separate internal URL. Run browser script files via the existing Playwright script runner, not `node verify-byok.mjs` (the file defines an entry function). Never enable the real provider origins to get a passing test.

### T0 — Baseline and isolated work branch
- Implements: R9 (enabler). Depends on: none. Risk: low. Files: progress file only (untracked).
- From the checkout containing this plan, verify `git merge-base --is-ancestor 1f31ee7 HEAD`; inspect `git diff --name-only 1f31ee7..HEAD` for intervening application changes. Create `plan/wave-a-review-fixes` from the reviewed application revision plus any plan-only commit. Use a separate clean worktree if tracked user edits are present; copy these three plan files there if uncommitted. Preserve all unrelated untracked files. Record baseline SHA, migration and suite results. Read the repository and web `AGENTS.md` before editing.
- Check: `RT tests -q -rs`, `WEB test`, `WEB lint`, `WEB build`, `WEB check:homepage-css` → baseline green with real DB and clean export interpreter. If tooling is damaged, reinstall web dependencies using the existing frozen lockfile, or use the named fixture Python environments; do not change dependency versions. Baseline checkpoint: record existing SHA, no empty commit.

## Done when

All requirement checks above and T16 pass on the final local application SHA. Record commands, test counts, deliberately untested live gates, and any blocked checks. Prior fixture results do not count as evidence for the fixes. Do not mark complete on a skipped DB suite, unit tests alone, or a browser run against stale services.
