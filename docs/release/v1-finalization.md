# Legible v1 finalization evidence

Baseline `2fd5549`: disposable PostgreSQL migrations current; 134 runtime tests and 117 web tests passed, plus lint, build and homepage CSS. No production systems were used.

## Authorization and privacy preflight

| Gate | Status | Evidence / owner |
|---|---|---|
| Primary and fallback rights and rates | **Unverified** | Previously configured Bolt/Lightning are historical operator observations, not a current config check or permission. Runtime operator must privately record exact endpoint, both model IDs, account class, paid and public-beta rights, USD rates, billed-token maxima and treatment of customer data. No real-provider traffic in this execution. |
| Browser drafts and generated files | **Inventory only** | Drafts are browser-local; JSON/Python files and clipboard can outlive the account. The privacy owner must state limits, teach local removal, and verify user-facing instructions before public invitations. |
| Hosted prompts, stream/approval data, checkpoints and source | **Inventory only** | Hosted runtime records guarded events, approvals, checkpoints and immutable exports; historical rows are not retroactively scrubbed. Source is scoped to paid authors; workspace-visible run metadata has a different scope. Retention/deletion periods and an operator procedure are unsigned. |
| Provider, logs and backups | **Unverified** | Provider handling, log retention and backup expiry/restore behavior require the operator's private evidence. A hosted deletion cannot recall copies or guarantee erasure from backups before their expiry. |
| Support, terms, privacy and IP | **Unverified** | No tested published terms/privacy/support route in this checkout. Founder must approve wording, support contact, asset/dependency attribution and contributor rights, including authority to distribute bundled code. This is not a legal or DLP certification. |

**Fallback:** no open hosted inference or invitations using it. Demonstrate the editor or a clearly labelled synthetic fixture recording. No outreach or private customer information used here. Do not publish private strategy, provider agreements or financial evidence by default.

## Opt-in design-partner register

After the founder approves the privacy notice, ask each participant for opt-in before keeping a record. Keep identity/contact/consent separately from the register. Use pseudonymous participant IDs, date in UTC, `demo_completed`, `modified_completed`, `meaningful_return`, `export_succeeded`, `export_failed`, `run_failed`, and a fixed feedback category (`setup`, `policy`, `tool`, `export`, `cost`, `other`). No workflow data, secrets, transcript, or payment identifiers. A proposed pilot retention period is 30 days after the final interview; the founder must approve it and assign a deletion owner before enrolling anyone. Remove both the record and its contact link on withdrawal; already-anonymized totals need not be attributed back.

Synthetic example: participant A completes the unchanged template twice, successfully edits and runs their own graph, returns on day four to test it and fails to export; participant B completes the template yesterday and has no seven-day observation window. The scorecard shows two activations, one own-workflow user, one meaningful return out of one fully observed participant, zero successful exports and one export failure. Count each first milestone once per participant; compare spend by cohort from aggregate model ledger data, not from individual prompts. No production analytics or real participant data was collected.

## Candidate and local rehearsal

Application/test revision: `21a1260b32d34abda6958f04a3caff4548c9d27e`. Evidence-only commits do not change its application tree. See `runtime/README.md` for required `009_hosted_budget.sql`, configuration, rate assumptions and drain procedure. The owner needs explicit least-privilege staging grants for the new tables, not a production admin credential in the application.

- Final local checks: 139 runtime and 119 web tests, production build, lint, and homepage CSS passed.
- PostgreSQL: forced a failure between migration DDL and ledger insert; the DDL rolled back. Two concurrent runners and an additional re-run preserved one ledger entry. Existing runtime/web migration reads passed against the review databases.
- Browser: the production build passed the Free journey and stream recovery at 1440 and 390 px. The Free journey verified a masked synthetic email. From a fresh tab, the historical source check verified the older snapshot, exact response/display/copy, no run or approval mutation, wrong-author denial, and missing-snapshot handling. After fixture downgrade it denied the same authored snapshot. To repeat, run `node scripts/seed-historical-source.mjs` in `web/` against the dedicated loopback `legible_test` on port 55437, then the matching Playwright script. Repeat with `node scripts/seed-historical-source.mjs --downgrade`. The script deliberately refuses other hosts, ports and DB names.
- Strict approval and drain: on the local fixture, strict input was blocked before admission. A separate benign run reached approval. With new admissions closed, the runtime process restarted; the original requester reconnected, a sensitive edit was rejected, and approval completed. PostgreSQL showed one approval request, one resolution, one tool effect and one terminal completion. The next new run was refused and the local switch was restored. This was a same-revision recovery rehearsal, not a staged upgrade or rollback.
- Capacity: one runtime with the new budget ledger completed 60 local fixture runs with peak provider overlap of three. Shared workspace p95 admission/first event: **438/534 ms**. Split workspaces: **46/418 ms**. Tests also covered bounded reservations, fallback denial, outstanding holds, idempotent settlement and a prior-month hold. The synthetic prices and timings do not establish provider permission, billing accuracy at the actual endpoint, or paid viability.

## Hosted and commercial decision

| Decision / gate | Result | Evidence still required |
|---|---|---|
| Local candidate | **Pass** | Reproducible local checks above; only synthetic data and rates. |
| Exact-SHA CI and matching staged artifacts | **Unverified** | Release operator: authorized PR handoff, web/runtime/integration checks, matching artifact revisions and isolation. No PR or push from this execution. |
| Owner migration, restore and rollback | **Unverified** | Schema/release operators: rehearsal on isolated staging with least-privilege role checks, successful backup restore, pin a compatible rollback pair. Never roll back to raw Python SSE or policy bypass. Keep admissions closed if no safe pair is ready. |
| Real provider and monitoring | **Unverified** | Runtime operator: authorized account and rate sheet for both models, shared/split provider smoke, upstream overlap and budget reconciliation. Measure staging detector latency and monitor provider errors, stuck approvals, quota `429`, capacity `503`, drain state and terminal failure rate. |
| Free hosted beta | **No-go pending gates** | Separate production go/no-go after privacy/support clearance and staging drain, restore and signed smoke. Until then, use the editor or labelled recording for discovery. |
| Paid Developer pilot | **No-go pending demand and settlement** | Founder: observe five initial developers, obtain two independent concrete requests to pay, and approve a scoped feature plan for two design partners. Obtain merchant and payout approval for Paddle or confirm invoicing and bank transfer for a separately authorized B2B pilot. No payment integration or manual grant workflow was added. |

After clearance, record the named operators, exact artifact IDs, rollback pair and escalation channel before scheduling a window. The broader business measurements and conditional pilot slice remain in the [revised plan](../plans/legible-v1-finalization.md). No deployment, external outreach, payment or model-provider charges were made.

## Weekly quota follow-up baseline

Base `0f61bae`: both migration sets were current in disposable PostgreSQL, with 139 runtime and 119 web tests passing. The previously recorded dates and quotas above refer to that base.
