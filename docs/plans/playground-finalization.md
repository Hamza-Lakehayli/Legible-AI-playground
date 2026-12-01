# Finalize the Playground release

Type: FEATURE  
Executor: `run-plan` skill. Progress: `docs/plans/playground-finalization.progress.md` (out of git).

## Requirements

| ID | Requirement | Acceptance check | Source |
| --- | --- | --- | --- |
| R1 | Resume a hosted workflow paused for approval across a runtime restart. | T2–T4: restart against the same Postgres database, approve or reject the original request, and verify one terminal outcome and no duplicate tool execution. | Final review; original framework roadmap |
| R2 | Reopen and copy the exact source of a completed run after refresh. | T5–T6: refresh, reopen the run, and compare the clipboard with the original artifact; another user cannot retrieve it. | Final review |
| R3 | Make the local handoff reproducible and honest. | T7: install in a clean Python 3.13 environment and run the exported refund workflow with documented prerequisites. | User’s copy-and-run requirement; final review |
| R4 | Coordinate web and runtime release, verify production, and document sign-off. | T8–T9: CI green, matching release revisions verified, signed-in refund smoke and copied-script smoke completed. | User’s finalization request |
| R5 | Keep Code read-only and isolated from hosted execution. | T5–T7: opening, refreshing, and copying Code cannot mutate a run, submit an approval, call a model, or execute code on the runtime. | User’s security requirement |

## Goal and done-when

The production Playground still offers the quiet Steps view, Output, Usage, and Evaluation. A refund run can survive a restart while waiting for approval. Its author can reopen that run and copy the recorded Python artifact after refresh. The copied artifact runs the same workflow logic with local credentials and approval input. No release is marked complete until the production and local-copy smoke checks pass.

## Baseline and decisions

- Worktree: `C:\Users\hp\Documents\frontend-study\e-commerce-p1`. Review baseline: `667f9d6` on `plan/playground-code-export`; verified production Vercel commit: `f2ad258`. Recheck both before executing.
- `runtime/app/builder.py::execute_workflow` currently invokes LangGraph without a checkpointer. `runtime/app/demos/governed_agent.py::_pending_approval` waits in process; `runtime/app/runs.py::recover_interrupted_runs` fails interrupted runs. Address the entire approval path, including approvals requested inside agent nodes.
- Preserve the same workflow engine for hosted and copied runs. Hosted persistence and local terminal interaction are adapters. The exported program must never need Legible sign-in or Postgres, and keeps tools mocked.
- Keep source snapshots immutable per run. Never fall back to regenerating past source from the current canvas. Persist only a run ID in browser storage, not a signing token or Python artifact.
- Code is a viewer and clipboard action only: render source as escaped text in a read-only `<pre><code>`, with no editor, upload, save, or execute controls. Source retrieval may authenticate, but uses a read-only GET and cannot create jobs, update the snapshot, or modify run or approval state. Do not add an endpoint that accepts Python or evaluates copied text. The local launcher must not call any hosted Legible endpoint; it uses the user’s provider configuration and local mock tools.
- Keep existing approval permissions, argument validation, workspace scoping, timeouts, and usage limits. Additive database migrations only. Never replay an unsafe action or silently approve an expired request.

## Tasks

### T0: Establish the finalization baseline
- Implements: R1–R4 (enabler). Depends on: none. Risk: low.
- Files: this plan.
- Start `plan/playground-finalization` from `667f9d6` or its verified descendant containing the runtime-owned export. Preserve existing work and record `origin/main`, the production web deployment, and the runtime revision.
- Check: `git diff --check`; from `runtime/`, `python -m pytest tests -q`; from `web/`, `pnpm lint`, `pnpm test`, and `pnpm build` all succeed. Record known warnings and skips.
- Commit: `Plan the final Playground release`.

### T1: Capture the approval-restart regression
- Implements: R1. Depends on: T0. Risk: low.
- Files: `runtime/tests/test_workflow_recovery.py`.
- Add restart tests for direct tool and agent-triggered approvals with a deterministic model and disposable Postgres. Check pending approval identity, approval/rejection, duplicate resume, and expiry. Assert the first restart test fails on the current implementation for the expected reason.
- Check: run `python -m pytest tests/test_workflow_recovery.py -q --runxfail` to confirm the missing resume behavior, then mark only the reproduced cases `xfail(strict=True)` until T4 so the baseline suite stays green.
- Commit: `Reproduce workflow approval loss across restart`.

### T2: Define the persisted resume record
- Implements: R1. Depends on: T1. Risk: high.
- Files: `runtime/migrations/002_workflow_resume.sql`, `runtime/app/workflow_checkpoints.py`, `runtime/tests/test_workflow_checkpoints.py`.
- Persist versioned checkpoints keyed by run ID, the original workflow and execution input, pending approval ID, expiry, and a conditional resume claim. Add uniqueness for each recorded tool execution key. Store no credentials. Use the existing asyncpg pool and `runtime/migrate.py`.
- Check: `python -m pytest tests/test_workflow_checkpoints.py -q` against disposable Postgres verifies double migration, duplicate claim exclusion, and lookup of the original pending approval.
- Fallback: use a pinned PostgreSQL LangGraph checkpointer for checkpoint storage and keep the application-owned approval claim and tool-execution uniqueness in the runtime schema. Run the same checks.
- Commit: `Persist workflow approval checkpoints and resume claims`.

### T3: Move approval waits to resumable graph boundaries
- Implements: R1. Depends on: T2. Risk: high.
- Files: `runtime/app/builder.py`, `runtime/app/demos/governed_agent.py`, `runtime/app/workflow_source.py`.
- Split model/tool preparation, wait, and execution into resumable boundaries. Persist enough agent state to continue without asking the model to recreate its tool request. Pause before tool execution; resume the same LangGraph thread with the recorded decision and revalidate edited arguments. Keep approval creation and tool execution out of replayable pre-interrupt code. Keep the copied launcher on the same graph with a local approval adapter.
- Check: `python -m pytest tests/test_builder.py tests/test_workflow_source.py -q` passes. Verify the copied script still pauses, rejection skips the mock action, and approved edits reach tool validation.
- Fallback: split the agent loop into checkpointed graph nodes for model call, approval, and tool execution if a nested interrupt would replay model calls or writes. Keep `execute_workflow` as the shared entry point.
- Commit: `Pause the shared workflow engine at checkpointed approvals`.

### T4: Resume pending runs safely in the hosted worker
- Implements: R1. Depends on: T3. Risk: high.
- Files: `runtime/app/runs.py`, `runtime/app/main.py`, `runtime/tests/test_workflow_recovery.py`.
- Amend startup recovery to retain valid checkpointed waits; expire overdue requests and fail interrupted work that cannot be safely resumed. In `resolve_approval`, durably record the decision and schedule the claimed original run; startup must pick up recorded decisions that were not dispatched before shutdown. Preserve existing SSE event types and ensure repeated decisions or reconnects never replay the action. Use persisted tool results on retry. Mark a run failed if its effect state is uncertain and cannot be reconciled.
- Check: remove the T1 expected-failure marks. `python -m pytest tests/test_workflow_recovery.py tests/test_runs.py -q` passes against disposable Postgres, including restart before decision, restart after decision is stored, rejection, expiry, and two workers competing for one resume.
- Fallback: drive resume from a transactional outbox drained by a single worker, retaining the same conditional claims, restart cases, and event contract.
- Commit: `Recover and resume pending workflow approvals`.

### T5: Serve immutable source by completed run ID
- Implements: R2, R5. Depends on: T0. Risk: low.
- Files: `runtime/app/runs.py`, `runtime/tests/test_runs.py`.
- Add `GET /runs/{run_id}/source` using the existing bearer validation and run author plus workspace checks. Return the persisted `workflow.source` artifact without rebuilding it. Return 404 for old runs with no snapshot and for unauthorized run IDs. Keep the existing stream contract during migration.
- Check: `python -m pytest tests/test_runs.py -q` verifies byte-for-byte equality with the recorded snapshot, old-run behavior, and denial to same-workspace non-authors and cross-workspace users. Repeated GETs leave run, approval, and event records unchanged and dispatch no worker.
- Commit: `Serve recorded workflow source to its author`.

### T6: Restore Code after refresh
- Implements: R2, R5. Depends on: T5. Risk: low.
- Files: `web/components/builder/flow/code-panel.tsx`, `web/components/console/use-run-session.ts`, `web/lib/run-client.ts`.
- Remember the latest workflow run ID in session storage after completion, separately from the active-run pointer. Pass it through the run session, or expose it through the Code panel’s existing `runId` input. Load source on Code open with a fresh cached token through the existing run client; use the stream artifact when present. Never show a stale response for a different run; handle 401, 404, and temporarily unavailable runtime distinctly.
- Check: `pnpm test`, `pnpm lint`, and `pnpm build` pass. In a mobile browser using a mocked run, copy the source, reload in the same tab, reopen Code and compare the clipboard, then start a second run and verify the first artifact cannot flash or be copied as the second.
- Security check: source containing markup renders as literal text. Opening Code can fetch a bearer token from the web app and GET the snapshot; copying makes no network request. Assert there are no requests to hosted run creation, approval mutation, or model endpoints from either action.
- Commit: `Reopen a completed workflow source after refresh`.

### T7: Finish the local setup and parity contract
- Implements: R3, R5. Depends on: T3. Risk: high.
- Files: `runtime/app/workflow_source.py`, `runtime/tests/test_workflow_source.py`, `web/components/builder/flow/code-panel.tsx`.
- Supply the tested Python version and an exact dependency set for the portable artifact. Keep the hosted model names, fallback, and budget; document how to configure the local provider endpoint and key without serializing hosted secrets or URLs. Explain that the source and workflow configuration match the run, while inputs, credentials, endpoint settings, and model responses can differ. Give complete Windows and macOS/Linux setup and run commands.
- Check: `python -m pytest tests/test_workflow_source.py -q` passes. Install exactly the displayed dependencies in a clean Python 3.13 environment; run the copied script against a deterministic endpoint and assert expected branch, output, approval, and rejection. Confirm no Legible credentials or database are needed.
- Security check: run the copied script with only the deterministic provider reachable; it completes without contacting a hosted Legible service or changing hosted state.
- Fallback: embed a pinned `requirements.txt` block in the copied artifact and instructions if the install command becomes too long; verify installation from that exact block.
- Commit: `Make exported workflow setup reproducible`.

### T8: Stage and coordinate the release
- Implements: R4. Depends on: T4, T6, T7. Risk: high.
- Files: `runtime/README.md` (release and rollback notes).
- Run final verification locally and in CI. Record a candidate SHA, current deployment IDs, runtime service revision, migration status, and rollback pair. Rehearse on a staging runtime with disposable Postgres and a matching web preview. Apply the additive migration, deploy the runtime first, validate health and compatibility with the previous web build, then deploy the web app. For production, repeat the verified order from the approved SHA. Drain active work before restarting any legacy worker; do not use a database rollback that removes checkpoints for waiting runs. Do not change secrets.
- Check: CI succeeds for the candidate SHA; runtime `/healthz` returns 200 and a source/recovery smoke check passes; Vercel reports the candidate SHA ready and attached to `legible-ai-playground.vercel.app`.
- Fallback: use a separately staged runtime and web preview to validate the pair before promotion. If production access or rollout authorization is missing, stop at the verified candidate; do not mark R4 met.
- Commit: `Document the coordinated Playground release and rollback`.

### T9: Verify production and record sign-off
- Implements: R4. Depends on: T8. Risk: high.
- Files: progress file only.
- Using an authorized signed-in session, start the seeded refund demo. Confirm the Steps rows stay collapsed by default, approval pauses before the mock action, and the accepted run populates Output, Usage, and Evaluation. Refresh and copy the same run’s Python. Run the copied script locally with configured provider credentials; verify the approval gate and final output. Verify restart and rejection on staging rather than deliberately restarting production during a smoke test.
- Check: record the deployed revisions, CI URL, smoke date, and observed outcomes. Do not record credentials or full sensitive payloads.
- Fallback: if sign-in or provider credentials are unavailable, verify the staging workflow against the deterministic provider and mark live-provider sign-off pending. A fixture is not production sign-off.

## Final verification and traceability

- Runtime: `python -m pytest tests -q` (include the disposable Postgres integration cases).
- Web: `pnpm install --frozen-lockfile`, `pnpm lint`, `pnpm test`, `pnpm build`, and `pnpm check:homepage-css`.
- R1: T1–T4 restart and duplicate-resume checks. R2: T5–T6 authorization and refresh checks. R3: T7 clean-environment replay. R4: T8–T9 release, rollback readiness, and smoke evidence.
- R5: T5 verifies retrieval has no side effects, T6 verifies read-only UI and network behavior, and T7 verifies local execution is independent of hosted services.
- Keep new providers, reasoning controls, run comparison, and real external tool integrations out of this release.
