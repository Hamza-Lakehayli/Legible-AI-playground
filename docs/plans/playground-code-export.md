# Playground: runnable Python export

Type: FEATURE  
Executor: `run-plan` skill. Progress: `docs/plans/playground-code-export.progress.md` (out of git).

## Requirements

| ID | Requirement | Acceptance check | Source |
| --- | --- | --- | --- |
| R1 | Ship after LangChain adapters and LangGraph workflow execution reach parity. | T0: the migrated refund workflow passes its runtime integration tests, including rejection and resume. | User |
| R2 | Add a Code tab showing copyable Python for the current canvas draft. | T2: edit a prompt or branch, reopen Code, and verify the preview and clipboard reflect the draft. | User |
| R3 | The copied workflow runs on the user's machine with their own environment. | T1/T3: run the exported refund workflow from a clean directory with the documented Python version and dependencies. | User |
| R4 | Preserve supported workflow behavior and approval gates without exporting secrets. | T1/T3: local approve/reject runs take the expected branches, rejection never executes the gated tool, and unsupported configurations cannot be copied as runnable code. | Derived: a runnable export should match the canvas and keep its safeguards. |

## Goal and scope

Open **Code** from the canvas without having to start a run. Preview Python, click
**Copy Python**, and follow the setup instructions to run it locally. The first
release supports the refund template and workflows made entirely of the same
verified node, provider, and mock-tool capabilities. Steps remains the default
run-details tab. Do not add other export languages, real third-party tool
integrations, a hosted code runner, or changes to production credentials.

## Context and decisions

- `web/components/builder/flow-app.tsx` owns the live `WorkflowSpec` and prepares runtime graphs with `toRuntimeGraph` and `collectAgents`. Reuse that conversion. Export the current draft, including unsaved edits, rather than fetching a previous run or a saved browser copy.
- `web/components/builder/flow/run-details-panel.tsx` provides the existing tab interaction pattern. Code belongs to the canvas, so access to it must not depend on run details being open.
- `runtime/app/builder.py` currently executes workflow nodes directly. Use the compiler and capability validation introduced by the migration as the source of truth for export. Carry the verified Python version and dependency pins from that implementation rather than choosing versions before migration.
- Export runnable Python plus setup instructions (virtual environment, pinned dependencies, provider variable names, and `python workflow.py`). Use the user's own provider credentials via environment variables. The export must not require Legible sign-in, API tokens, or its database.
- Keep refund tools mocked. Preserve approvals using a local checkpointer and explicit approve/reject input. Resume with the same thread ID and keep tool side effects after the approval boundary. See [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) and [LangChain models](https://docs.langchain.com/oss/python/langchain/models).

## Tasks

### T0: Verify the migration baseline
- Implements: R1. Depends on: none. Risk: low.
- Files: `runtime/app/builder.py`, `runtime/requirements.txt`, `runtime/tests/test_builder.py`.
- Do: Confirm the refund graph executes through LangGraph and its model adapter through LangChain. Record the migrated compiler entry point, supported capabilities, Python version, and dependency pins in the progress file. Start `plan/playground-code-export` from the verified baseline and preserve existing user changes. If migration is absent or parity tests fail, block the dependent tasks.
- Check: from `runtime/`, `python -m pytest tests/test_builder.py -q` passes and covers branches, approval resume, and rejection before tool execution.
- Commit: plan baseline only.

### T1: Generate portable Python from the validated workflow
- Implements: R3, R4. Depends on: T0. Risk: high.
- Files: `runtime/app/workflow_export.py`, `runtime/app/runs.py`, `runtime/tests/test_workflow_export.py`.
- Do: Add a read-only export endpoint next to the existing run routes, reusing the migrated workflow request validation and compiler. Return source and setup instructions, or a specific unsupported-capability error. Serialize prompts, labels, and graph data as data rather than interpolating them into Python statements. Include only allowlisted configuration fields and environment variable names. Exported code must run independently of Legible services and keep the verified decision and approval behavior.
- Check: from `runtime/`, `python -m pytest tests/test_workflow_export.py -q` passes. Tests compile and run the generated source with a deterministic model fixture in a clean directory, exercise approval and rejection, and cover quoted/multiline prompts, unsupported nodes/providers, and absence of hosted credentials.
- Fallback A: Emit a self-contained template with an embedded validated graph and verified node implementations if the hosted compiler itself cannot be packaged without FastAPI or Postgres. Require the same parity tests.
- Commit: `Export portable LangGraph workflow code`

### T2: Add Code to the canvas
- Implements: R2. Depends on: T1. Risk: low.
- Files: `web/components/builder/flow-app.tsx`, `web/components/builder/flow/code-panel.tsx`.
- Do: Add the Code tab beside the canvas view. Fetch the export only when requested, using the current draft and the existing runtime authorization flow. Invalidate the preview on edits and prevent a late response from an older draft from enabling Copy. Show read-only source, setup instructions, Copy success/failure, and specific validation or unsupported states. Keep the run dock's Steps tab independent.
- Check: from `web/`, `pnpm lint` and `pnpm build` pass. In a browser, verify Code is reachable before starting a run, copied text matches the preview, editing the draft invalidates stale code, and keyboard/touch can operate the tab and Copy.
- Commit: `Add a copyable Python tab to the workflow canvas`

### T3: Verify the copy-and-run handoff
- Implements: R2, R3, R4. Depends on: T2. Risk: high.
- Files: `runtime/tests/test_workflow_export.py` if coverage is missing.
- Do: Copy the exported refund workflow from the UI to `workflow.py` in a clean directory. Create the virtual environment and install the exact pins listed in the tab. Run `python workflow.py` using the supported provider setup, checking both approval decisions.
- Check: approval pauses before the mock tool executes; approval resumes on the same thread without duplicate execution; rejection prevents the mock action. The output and branch match the equivalent hosted fixture. No Legible credentials are required locally.
- Fallback A: If a provider credential is unavailable, run the copied source with the deterministic test provider and report that live-provider smoke coverage remains blocked.
- Commit: `Cover the copied workflow local-run handoff` if the test file changes.

## Final verification

- From `runtime/`: `python -m pytest tests -q` passes.
- From `web/`: `pnpm lint`, `pnpm test`, and `pnpm build` pass.
- R1: T0 parity gate; R2: T2 browser checks and T3 copy; R3/R4: T1 export tests and T3 local execution.
