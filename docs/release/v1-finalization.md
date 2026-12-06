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
