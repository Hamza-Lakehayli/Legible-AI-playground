# Legible AI — Multi-provider inference, Free tier and Bring Your Own Key (BYOK)

**Document type:** product specification + executable engineering plan  
**Date:** 2026-12-06  
**Status:** proposed; no implementation or deployment authorized  
**Baseline:** `Hamza-Lakehayli/Legible-AI-playground`, `new-production`, commit [`cf749b12ab7e9975c58236dc23601091e904f8ef`](https://github.com/Hamza-Lakehayli/Legible-AI-playground/tree/cf749b12ab7e9975c58236dc23601091e904f8ef)  
**Audience:** founder, implementation agent, reviewer and release operator  
**Scope:** inference connectivity and funding modes; not a general integration marketplace, billing launch or external tool execution release.

> **Decision:** Legible should provide a small, controlled pool of platform-funded inference for its Free users, and allow signed-in users to connect their own provider API credentials. Both modes use the same workflow engine, policy checks, approval handling and trace experience. The funding source must be explicit and must never change silently.

## 1. Executive summary

Legible currently has an NVIDIA-specific OpenAI-compatible client, a Free allowance of ten hosted runs per workspace per calendar week, a paid entitlement model, and PostgreSQL-backed reservations for hosted inference. The existing architecture is a strong foundation, but one endpoint, one credential and a model-only fallback are not enough for the next product phase.

The new release should introduce a provider-neutral inference layer and two separate execution modes:

| Mode | Who pays for model inference? | Who supplies credentials? | Who may use it? |
| --- | --- | --- | --- |
| **Legible Free** (`hosted_free`) | Legible, via authorized free allowances and an optional operator-funded budget | Legible operator; never exposed to users | Signed-in Free and paid users, within their applicable hosted allowance |
| **My API key** (`byok`) | User's own provider account, including any free quota that account legitimately has | User, through a secure connection flow | Signed-in Free and paid users; independent platform fair-use limits apply |
| **Legible paid credits** (`hosted_paid`, future) | Legible, funded by verified subscription or separately purchased credits | Legible operator | Not enabled until pricing, billing and margin gates pass |

Guest users retain the visual editor, synthetic demonstrations and replay without an inference credential. BYOK is available to Free accounts in the proposed initial release: it is a way to keep building after hosted credits are exhausted and is not itself a paid feature. The founder should confirm this product choice before implementation; paid value should come from professional tooling, collaboration, export and evaluations rather than merely holding a user's provider key.

Do not promise unlimited BYOK. Legible still incurs runtime, database and support costs even when it does not pay the model provider.

### Success criteria

1. A Free user can run the seeded refund workflow using an approved Legible-managed model and see the actual provider, model, usage and funding mode.
2. When Free hosted capacity is exhausted, the editor and existing runs remain available. The UI offers the next reset, a connected BYOK option or replay; there are no hidden paid requests.
3. A Free user can connect an OpenAI or Groq API key, select a supported model, run the same workflow, and remove the connection. The provider account bears its own charges; Legible's hosted run allowance and financial ledger are unaffected.
4. Direct-provider and gateway connections share one user experience. Anthropic and Gemini use appropriate native protocol adapters; compatible endpoints share an adapter only where their capabilities have been verified.
5. Cross-tenant access, key leakage, duplicate admission, hidden funding changes and tool-policy regressions are prevented by tests at real trust boundaries.
6. No customer-facing hosted provider is enabled until its applicable terms, data handling, rates, limits and model capability tests have been recorded and approved.

## 2. Baseline and constraints

The baseline has the following relevant implementation details:

- `runtime/app/config.py`: `nvidia_api_key`, `nvidia_base_url`, `nvidia_model`, `fallback_model` and hosted budget configuration; default hosted budget values are zero until configured.
- `runtime/app/model_requests.py`: OpenAI-style `/chat/completions`, bounded responses, time budgets, cancellation, fallback attempts and usage normalization. The hosted reservation callback is supplied through a context variable.
- `runtime/app/hosted_budget.py` and migrations `009_hosted_budget.sql`, `010_hosted_budget_anomalies.sql`: reservations, run/workspace/global caps, unsettled holds and durable anomaly shutdown.
- `runtime/app/runs.py`: signed entitlement validation, UTC quota windows, daily usage ledger, idempotent request admission, worker leases, approval persistence and SSE replay.
- `runtime/app/builder.py` and `runtime/app/demos/governed_agent.py`: model invocation, workflow execution and tool governance. Current hosted tools are seeded/mock tools; this plan does not make arbitrary external tools available.
- `web/lib/entitlements.ts`: Free ten hosted runs/week, verified Pro sixty runs/day; Pro requires an active verified live subscription and an unexpired paid period.
- `web/components/builder/flow/agent-fields.tsx`: free-text model field currently refers to the server's NIM default. Provider logos are already present in `web/public/images/providers/`.
- `web/lib/builder/store.ts`: local drafts and JSON bundle import/export. `runtime/app/workflow_source.py`: historical Python source snapshots.
- The web and runtime own separate PostgreSQL schemas. Preserve one writer per schema. Do not introduce direct cross-schema secret reads or shared database owner credentials.
- The existing release record reports 157 runtime and 121 web tests passing locally. That evidence is historical and is not proof of production readiness. Exact-commit CI, provider authorization, staging grants, billing reconciliation and rollback remain open gates.

**Do not change existing approval semantics, tool validation, guardrail enforcement, run recovery or source entitlement rules as a side effect of adding providers.** Re-run the existing tests as well as the new matrix.

## 3. Provider strategy and candidate catalogue

Separate the company providing the model from the service that serves it. For example, `OpenAI / GPT-OSS 20B via Groq` is not the same connection as `OpenAI API / a GPT model`. Provider, model and credential ownership are separate fields.

### 3.1 Legible-managed Free capacity

These are candidates based on the preceding provider research, not granted production capacity or a permanent pricing promise. Limits, model availability, eligible countries and acceptable use can change; obtain current official evidence and check the actual account before enabling a route. One legitimate account/organization per applicable arrangement; do not create or coordinate accounts to circumvent quotas.

| Provider | Candidate models to benchmark | Free capacity previously identified | Launch decision |
| --- | --- | --- | --- |
| Groq | `openai/gpt-oss-20b`, `openai/gpt-oss-120b` | Previously published model-specific Free limits; confirm actual shared/independent scopes, RPM, TPM, RPD, TPD and current production permission | First candidate; enable only on approval |
| Cloudflare Workers AI | GLM-4.7 Flash, Gemma 4 26B A4B | Previously published 10,000 neurons/day, shared allowance; verify model units and Free eligibility | Secondary candidate; own unit-meter and endpoint adapter |
| OpenRouter | Selected `:free` model variants, including approved Nemotron or Gemma variants when available | Previously documented 50 free requests/day or 1,000/day after at least $10 in eligible credit purchases; confirm current rules and model/provider routes | Supplementary; require pinned allowed upstreams and privacy constraints |
| Z.ai | GLM-4.7 Flash, GLM-4.5 Flash | Selected zero-price models; account-specific limits and availability not established | Disabled pending terms and limits clarification |
| Google Gemini | Selected current Flash / Flash-Lite models | Model/account-specific free quotas | Disabled for general hosted Free due to free-data-use and regional terms; reconsider only with documented eligibility |
| NVIDIA NIM developer trial | Existing Nemotron endpoint | Developer trial is not a production subsidy | Disabled for public hosted inference unless separately authorized |

Use stable, tested models rather than preview models for the default workflow. Verify function calling using the exact model, endpoint and upstream route, not merely a marketing capability label. Never assume that the model's open-weight license grants use of a particular hosted API or that a provider's application integration clause necessarily authorizes every free-tier use case.

Do not add a provider solely because it has a free model. Reliability, permission, privacy and total cost of integration matter more than the number of provider logos.

### 3.2 User-owned provider connections (BYOK)

A provider may offer no free inference at all and still be a valuable BYOK option. Users obtain a key from their own account; Legible must not claim that a ChatGPT or Claude subscription includes API credits, or request chat session tokens, cookies, passwords or consumer OAuth credentials as substitutes for authorized API access.

| Provider | Category / API approach | Example connection options | Official setup / reference | Delivery wave |
| --- | --- | --- | --- | --- |
| OpenAI | Direct; OpenAI API adapter | Supported current GPT family, with tool-capable models exposed by approved catalogue | [API keys](https://platform.openai.com/api-keys), [API docs](https://platform.openai.com/docs) | A |
| Groq | Inference host; OpenAI-compatible adapter | GPT-OSS models and other verified tool-capable models | [Keys](https://console.groq.com/keys), [docs](https://console.groq.com/docs) | A |
| OpenRouter | Gateway; OpenAI-compatible adapter with routing controls | Supported free and paid model variants, restricted upstreams | [Keys](https://openrouter.ai/keys), [docs](https://openrouter.ai/docs) | A |
| Anthropic | Direct; native Messages adapter | Supported Claude models with tools | [Console](https://console.anthropic.com/), [docs](https://docs.anthropic.com/) | B |
| Google Gemini | Direct; native Gemini adapter | Supported Gemini models; region/data handling disclosures | [API keys](https://aistudio.google.com/apikey), [docs](https://ai.google.dev/gemini-api/docs) | B |
| DeepSeek | Direct; OpenAI-compatible adapter with tested model-specific behavior | Supported DeepSeek chat/reasoning models | [Platform](https://platform.deepseek.com/), [docs](https://api-docs.deepseek.com/) | B |
| Cloudflare Workers AI | Inference host; compatible endpoint with account context and scoped token | Approved Workers AI text/tool models | [Dashboard](https://dash.cloudflare.com/), [docs](https://developers.cloudflare.com/workers-ai/) | B |
| Mistral AI | Direct; compatible or dedicated adapter where needed | Current function-calling Mistral models | [Console](https://console.mistral.ai/), [docs](https://docs.mistral.ai/) | C |
| xAI | Direct; compatible adapter | Supported Grok models | [Console](https://console.x.ai/), [docs](https://docs.x.ai/) | C |
| Z.ai | Direct; compatible/dedicated adapter | Current supported GLM models | [Platform](https://z.ai/), [docs](https://docs.z.ai/) | C |
| Other hosts (Cerebras, Together, Fireworks, etc.) | Inference host; verify each contract | Selected models after demand | Provider official docs | Later |

Wave A is the first commercially useful vertical slice, not a requirement to build the entire table before release. Waves B and C are prioritized by customer requests and adapter verification. OpenAI and Anthropic are strategically important direct providers; do not advertise them until their actual integrations work.

**Not in v1:** arbitrary custom base URLs, localhost/Ollama from the hosted runtime, arbitrary headers, private network endpoints, AWS Bedrock IAM, consumer subscription token forwarding or unrestricted model discovery. A future self-hosted/local runner can address local models safely without opening SSRF paths in the cloud service.

### 3.3 Provider clearance record

Create an operator-maintained, versioned register with only non-secret fields:

| Field | Required evidence |
| --- | --- |
| Provider + exact model + upstream | Actual endpoint, model identifier, protocol and route constraints |
| Funding mode | Authorized hosted Free, hosted paid or BYOK; explicitly separate |
| Usage rights | Official terms URL, review date, any customer-facing restrictions; written clarification if ambiguous |
| Free quota scope | Organization/account/project/model/shared pool; reset, request, token and other unit limits |
| Billing | Exact billable token/unit semantics, input/output/reasoning/cached rates, rollover behavior and charge ceiling |
| Privacy | Retention, training, geography, subprocessors and any upstream routing restrictions |
| Reliability | Tool-call schema and response tests, context/outputs, rate-limit handling, retry rules, latency |
| Approval | Named operator, status, effective date, next review trigger, evidence reference |

Only an explicitly approved route can enter the hosted pool. An unknown, expired, incompatible or disabled route must fail closed. BYOK routes also need supported API terms, user-facing disclosures and tested behavior; ownership of the key is not a privacy or policy exemption.

## 4. Product experience

### 4.1 Dashboard: Settings > AI providers

Build a dedicated provider-connections page separate from the existing guardrails and billing pages.

- Two clearly labeled sections: **Legible Free models** (no user secret required) and **Connect your own provider**.
- Cards distinguish model vendor, serving provider and gateway. Show provider logo, connection status, supported capabilities and the key creation link.
- Connection flow: choose provider, open its official key page, enter API key in a password-style field, provide required non-secret account/project metadata only if supported, review billing/data notice, save and optionally test.
- Connection status: not connected, untested, connected/last verified, invalid/revoked, temporarily rate limited, provider unavailable. A connectivity test does not imply every model is available or the user has funds.
- Never reveal a saved key. Show label and created/rotated/last-checked dates; avoid displaying key prefixes/suffixes unless specifically justified. Offer replace, re-test, disconnect and optional cancel affected runs.
- Explain that provider credits and costs are governed by the user's own account. Testing may make a small billable request; require an explicit confirmation where a free metadata check is not available.
- One connection per provider per personal workspace in the first release. Do not implement shared team credentials or multiple account rotation for hosted quota expansion.

### 4.2 Playground: model and funding selector

At workflow level, provide a default model selection; Agent and LLM nodes may inherit it or override the model within the same funding mode. Initially, restrict one BYOK provider connection per run; later allow mixed providers only with explicit per-node funding and consent. Tools/decision nodes do not independently select model credentials.

Suggested UX:

```text
Run with
  (*) Legible Free     7 of 10 hosted runs remaining
      Next reset: Monday 00:00 UTC
      Model: Auto (approved free models) / explicit supported model

  ( ) My API key      Uses your provider account and its quotas
      Provider: OpenAI [connected]   Change / manage connections
      Model: [approved, available tool-capable model]
      Maximum output / run budget: [bounded defaults]

  [Run workflow]
```

Remaining balance must be read from the authoritative server, not inferred from a local counter. Show hosted allowance and service capacity separately. A user with unused weekly runs may still encounter depleted platform free capacity or a safety/budget shutdown. Preserve the editor, drafts, historical reads and pending approvals in those cases.

For guest users, explain the distinction before requesting sign-in; editing, template browsing, local JSON export and fixture replay stay accessible without model inference. For signed-in users with no BYOK connection, show a direct connection CTA, not an unexplained error. A failed connection test or a `429` must not switch the user into the other funding mode automatically.

### 4.3 Trace, usage and exports

Display the chosen funding source, serving provider, model, attempt outcomes, token/other billable units, latency and fallback reason. Show estimated cost only with a known verified rate; distinguish reported usage, estimated cost and provider-billed cost. BYOK estimates are informational, not charges collected by Legible.

Never expose API keys, credential IDs usable outside the workspace, authorization headers, request URLs containing secrets, raw provider error bodies or unbounded provider-specific data. Historical run pages must remain understandable after a connection is removed or a model is discontinued.

Keep existing source reveal entitlement and author-only access. An exact snapshot should include provider/model/protocol, funding mode, pinned execution configuration and safe environment-variable names, not secret values or a Legible-managed key. Local execution requires the user's own authorized credentials even when the hosted run used Free credits. Keep the planned readable project export as a separate future work item.

## 5. Architecture

```mermaid
flowchart TD
    U[Playground / provider settings] --> W[Next.js session + workspace authorization]
    W -->|purpose-scoped signed grant| R[FastAPI run admission]
    W -->|server-only connection management| V[Runtime-owned encrypted credential store]
    R --> P[Policy + guardrails + pinned execution plan]
    P --> M{Funding mode}
    M -->|hosted_free| Q[Shared provider quota + hosted cost reservations]
    M -->|byok| B[User connection + platform fair-use budget]
    Q --> A[Approved provider adapters]
    B --> A
    V -->|decrypt only at authorized dispatch| A
    A --> G[Normalized responses and usage]
    G --> P
    P --> T[Tool policy / human approval / checkpoint]
    T --> E[Safe SSE trace + persisted run history]
```

The provider router is a service inside the FastAPI runtime initially; no new microservice, queue or infrastructure is required merely to support more providers. Use a small explicit interface and typed provider registry instead of scattering vendor conditions across the builder and agent execution code.

### 5.1 Provider registry and model capability records

Define stable provider IDs such as `openai`, `anthropic`, `gemini`, `deepseek`, `groq`, `openrouter`, `cloudflare`, `mistral`, `xai`, `zai`. Keep protocol separate, e.g. `openai_chat`, `openai_responses`, `anthropic_messages`, `gemini_generate_content`, `cloudflare_workers`. An adapter is not automatically compatible with every model using its nominal protocol.

Suggested non-secret model record:

```yaml
provider_id: groq
model_id: openai/gpt-oss-20b
protocol: openai_chat
status: candidate            # candidate | approved | disabled | deprecated
funding_modes: []            # enabled only after clearance
capabilities:
  text: true
  tools: true                # verify against actual endpoint before approval
  parallel_tools: false      # conservative until tested
  structured_output: false
  streaming: false          # upstream streaming is distinct from existing SSE
limits:
  max_context_tokens: null  # do not invent values; approval requires known bounds
  max_output_tokens: null
routing:
  allowed_upstreams: []
  allow_unlisted_fallback: false
pricing_revision: null
clearance_revision: null
```

Store the operator-maintained catalogue in versioned server configuration (or a DB-backed catalogue with auditable revisions if later justified). Expose a filtered public model list without credentials, rate configuration secrets, private endpoints or upstream account identifiers. Disabling an entry takes effect for future dispatch, including resumed runs. Pin historical selection data for reproducibility, but do not allow a historical snapshot to override a current security or commercial disable switch.

### 5.2 Adapter contract

Define a provider-neutral internal message format for system/user/assistant/tool messages, tool schemas, tool result IDs, model selection, bounded output and cancellation. Keep existing policy validation independent of the provider.

```python
class InferenceAdapter(Protocol):
    async def complete(self, request: ModelRequest, auth: ProviderCredential,
                       deadline: float) -> ModelResponse: ...
    async def check_connection(self, auth: ProviderCredential) -> ConnectionCheck: ...
```

`ModelResponse` contains normalized text, tool requests, finish reason, usage, serving provider/model, request identifier (sanitized) and any bounded metadata needed to continue a tool-call conversation. It must not contain raw secrets, entire vendor response bodies or internal reasoning by default. Some providers require opaque continuation/signature fields for subsequent turns; preserve the minimum required provider-specific state in protected checkpoints, enforce size limits, and never present it as public reasoning or export it with secrets.

Adapters must handle:

- OpenAI-compatible chat completions and tool-call normalization; introduce a separate Responses adapter if the selected OpenAI models require it.
- Anthropic system instructions, tool-use blocks and matching tool-result messages; provider-specific token usage fields.
- Gemini function declarations, function calls/responses and required continuation metadata; keep regional and data-use eligibility explicit.
- Cloudflare scoped API token plus account identifier, service-specific unit accounting; do not treat neurons as ordinary tokens without a verified conversion.
- Gateway routes (OpenRouter) with explicit permitted upstream policy, no uncontrolled auto-routing, and serving-provider evidence where available. If upstream identity cannot be assured when required, disable that route.
- Bounded input and response payloads, connect/read/total timeouts, cancellation propagation, sanitized errors, usage normalization, validated structured tool arguments and unknown-response fail-closed behavior.

Use provider SDKs or a minimal maintained transport as appropriate. Do not introduce an unrestricted generic proxy. Avoid assuming an external framework already handles privacy, quota or tool semantics correctly.

### 5.3 Routing and fallback

Routing order for a new hosted attempt:

1. Resolve workspace, actor, funding mode, capability requirements and the approved route catalogue.
2. Remove routes without required tool/structured-output capability, compatible data policy, sufficient context/output bounds or current approval.
3. For explicit model selection, use that route or return a clear unavailable result. Never silently downgrade an explicitly selected model.
4. For `Auto`, prefer the benchmarked primary model (initial candidate GPT-OSS 20B via Groq), then approved alternatives (Cloudflare, then a specific OpenRouter route, subject to clearance).
5. Reserve provider capacity and financial exposure atomically before dispatch. Check worker ownership and current kill switches.
6. Invoke the selected adapter, settle usage, record outcome, and pass only a validated normalized response to the policy engine.
7. If the attempt fails in an eligible retry category, consider an approved compatible fallback within the same funding mode, consent scope, time and cost budgets. If none is eligible, stop gracefully.

Pin the initial route for the run by default. Never switch models while the provider requires an opaque continuation format unless the state can be safely converted. Do not retry or replay actual tool effects; a fallback applies only to a pending model call. No retry for invalid credentials, blocked guardrails, forbidden content, budget anomaly, explicit cancellation or a user-denied action. Use bounded retries and honor `Retry-After`; start with at most one fallback attempt, preserving the existing combined request deadline.

BYOK: default to the explicitly selected user's provider and model, without cross-provider fallback. Later, allow an opt-in policy naming specific connected providers and billable models; require the same workspace ownership, current consent and price bounds. Never fall back from BYOK to Legible Free or from hosted Free to a user's paid key automatically. A platform-funded paid fallback is also disabled by default; it requires a separately approved operator budget and clear product behavior.

## 6. Credentials and security design

### 6.1 Ownership and trust boundaries

Use runtime-owned credential storage and encryption, with Next.js acting as the authenticated control plane. Maintain the current one-writer-per-schema boundary.

- Browser submits a key only to an authenticated same-origin server endpoint over HTTPS. No key in query strings, URL fragments, cookies, analytics, client state persistence, localStorage, workflow JSON or a browser-issued runtime grant.
- Next.js validates session, workspace ownership, origin/CSRF and request size; then forwards the key over a protected server-to-server channel to the runtime credential service. Never log the request body. Clear form state after submission and never echo the key.
- Add a separate internal runtime origin/configuration for privileged operations. Use a short-lived purpose-scoped signed grant with audience, action, subject, workspace, connection ID where relevant, expiry and nonce; authorize again at the runtime. Public run tokens must not authorize credential management. Prefer an internal network/private ingress in staging and production. No raw key in a signed claim: signed tokens are not encrypted.
- Runtime stores encrypted user credentials in its own schema; only a narrowly scoped runtime role or secret service can access ciphertext/decryption capability. The web app can retrieve metadata through a purpose-specific endpoint but never plaintext.
- At dispatch, resolve a connection by server-validated workspace and actor plus connection ID; recheck active state and generation. Do not trust arbitrary IDs in imported graphs or client payloads. Decrypt only for the outbound authenticated provider request.
- Operator-managed provider credentials live in a secret manager or protected environment, never in the catalogue, repo, database usage events or browser. Keep production, staging and test keys separate.

### 6.2 Encryption and key lifecycle

Use reviewed authenticated encryption (e.g. AES-256-GCM or a managed KMS envelope scheme), a fresh nonce per encryption, and versioned encryption keys. Bind ciphertext to workspace ID, provider ID, connection ID and schema version via authenticated associated data. Separate encryption keys from the database, rotate them using an explicit tested migration or rewrap procedure, and never reuse the runtime signing key as an encryption key.

Store only what is needed: encrypted credential payload, provider, non-secret required account metadata, connection identity, owner/workspace, status, generation and timestamps. Do not store plaintext API keys or reversible display values. Keys may be temporarily present in process memory and must never be serialized into checkpoints, exception strings or tracing systems. Redact all credential-management request fields at the HTTP instrumentation layer; regex guardrails alone are not sufficient to detect arbitrary provider keys.

On replacement, increment the generation; an in-flight request already dispatched may finish, but future model dispatches require the newly authorized generation or an explicit restart/rebind. On disconnect, mark the connection revoked before deleting ciphertext; stop future requests, let pending tool approvals be reviewed safely, and surface a clear terminal state if further inference is needed. Never resurrect a deleted connection on worker restart. Advise the user to revoke the provider key at the provider for complete revocation; removing it from Legible cannot cancel a request already received upstream.

Account deletion must remove stored credentials and metadata according to an approved retention/deletion policy. Document encrypted backup retention and key destruction limitations; do not claim instantaneous deletion from backups. A database or ciphertext compromise and a KMS compromise require distinct incident procedures.

### 6.3 Egress and SSRF protection

Provider IDs resolve to server-owned HTTPS endpoints. Reject user-supplied URLs, arbitrary headers, credentials in URL, redirects to unapproved origins, private/loopback/link-local addresses, metadata endpoints and DNS rebinding paths. For Cloudflare account metadata, validate a constrained identifier, then construct the path on the fixed provider host. Verify TLS, restrict outbound network destinations where possible, and never forward auth to redirects. Rate-limit create/test/replace actions; apply bounded timeouts and provider concurrency controls to connection tests.

### 6.4 Data use and privacy

Before selection, disclose the destination provider, whether it is a gateway, known retention/training conditions, and that model input and tool results are transmitted externally. Use synthetic data for hosted demo templates. Where terms or region restrictions require it, block the route rather than relying solely on a checkbox. Never send existing run history to a new provider unless necessary for the selected execution and within the disclosed scope. Do not weaken existing PII/secret screening on model inputs, outputs, tool arguments, approval edits, traces or export snapshots.

## 7. Quotas, limits and cost accounting

Three independent limit systems are required. A provider's free quota is not the same thing as a Legible plan allowance or a financial budget.

### 7.1 Legible account allowances

| Limit | Initial policy |
| --- | --- |
| Hosted Free | Existing ten admitted hosted runs per workspace per Monday-to-Monday UTC week; preserve rollover and idempotency behavior |
| Verified Pro hosted | Existing sixty/day remains a code compatibility rule, not a new pricing promise; paid hosted availability remains disabled until commercial review |
| BYOK | Does not consume hosted Free or paid allowance; apply a distinct platform fair-use limit with a conservative configurable starting policy (proposed 30 admitted BYOK runs/day/workspace during beta) |
| Concurrency | Preserve existing global/workspace run and stream caps across modes; optionally add stricter per-provider concurrency limits |
| Execution bounds | Preserve bounded graph size, tool loop, per-call token maximum, total run/model-call budget, deadlines and payload limits for both modes |

The BYOK fair-use number is a proposed beta setting to validate, not a published entitlement. Prefer a single authoritative server configuration/entitlement rule and display the actual enforced value; it may be adjusted after measuring runtime and storage costs. Do not advertise BYOK as unlimited or as an exemption from governance.

Admission rules: an admitted run consumes one slot of its own mode even if it later fails or waits for approval. Validation, guardrail, missing connection, incompatible model, paused admission, capacity and exhausted quota rejected before admission consume no slot. Reconnect, approval resume, source reads and idempotent replay of the same request do not consume a new slot. Preserve existing historical hosted usage across migration; legacy runs count as hosted when the evidence supports it. Prevent a request ID from being replayed with a different funding mode, provider or graph.

### 7.2 Provider free-capacity meter

Track legitimate capacity by the provider-defined scope, not by API key. Multiple keys in the same account do not create independent capacity. Support shared and model-specific counters, request and token windows, rate limits, daily/monthly resets and service-specific units (e.g. Cloudflare neurons). A route must satisfy every applicable window simultaneously.

Use a conservative internal reservation before each attempt, including fallback. Use actual provider headers and usage reports where documented, preserve unknown consumption until safe reconciliation/reset, and apply an operator-configured safety margin. Handle `429` with the applicable backoff window; distinguish quota exhaustion from transient provider availability. Do not overstate remaining external capacity if a provider account is also used outside Legible. If a reliable capacity bound cannot be established, use a conservative operator-set limit or leave the route disabled.

Do not count usage only by successful requests: a failed or timed-out dispatch may still consume provider quota or incur charges. Reserve capacity before dispatch, settle known actual usage, and preserve uncertain usage until evidence or a defined safe rollover exists. Unknown is not zero.

### 7.3 Financial budgets and pricing

Extend the existing ledger rather than replacing it. It currently requires positive rates and reservations, and is keyed by model rather than serving provider/funding mode. Add a typed tariff model that distinguishes:

- `verified_zero`: a genuinely zero-priced route with documented limits and no automatic billable overflow; a zero-dollar reservation is valid only here, and still requires a provider quota reservation.
- `verified_paid`: configured nonnegative rates, explicit billable units/bounds, and a known worst-case charge; reserve money before every billable attempt.
- `unknown`: unavailable or ambiguous prices/billing bounds; fail closed for hosted use. Do not interpret a missing rate as free.

A free allowance that automatically bills overflow is **not** equivalent to a permanently zero-price endpoint. Either disable overage at the provider or reserve the paid worst case and count it against an explicitly authorized platform budget. Apply independent per-run, per-workspace and platform monthly monetary ceilings, and an optional provider-level ceiling. Meter monetary cost in integer micro-USD; record rate and quota policy revisions per attempt. Include all billable input/output/reasoning/cached/tool-related units supported by the actual contract. If units cannot be reliably normalized, leave the route disabled.

BYOK uses separate usage records and optional user-configurable estimated-cost/run bounds. No Legible-funded reservation or credit debit. Users must set authoritative spending limits at their provider because Legible cannot control other apps using their key or guarantee exact vendor charges. Still enforce Legible-side maximum calls, token bounds, runtime time, concurrency and any approved fair-use budget. If prices are unknown, show cost as unknown; do not fabricate a dollar estimate. If the user set a monetary bound that cannot be enforced conservatively, refuse dispatch rather than silently ignoring it.

### 7.4 Settlement and kill switches

Keep the current anomaly principle: on any known billed-unit overrun, retain the original conservative hold, persist bounded evidence, pause affected hosted dispatch/admission and require reconciliation. Preserve atomicity between anomaly evidence and shutdown. Never let a missing counter hide an observed overrun. Make settlement replay-safe and rate-versioned. Extend the ledger only after defining whether the shutdown applies to one route, all hosted funding or the whole runtime; unknown scope defaults to broader safety.

Retain the existing global maintenance/drain switch for all new admissions. Add a separate hosted billing/capacity switch so a hosted-only cost pause can allow BYOK only when that path is independently safe and explicitly tested. A security, schema or general runtime incident still closes both. In-flight billable attempts already dispatched may complete; avoid implying the kill switch cancels upstream charges. Maintain read/approval routes, with new model dispatch blocked as appropriate.

### 7.5 Illustrative economics

Ten weekly hosted runs equals forty over four complete weeks. Calendar months may touch up to six weekly quota windows, so use observed timing and not a hard assumption of forty runs per calendar month. At an illustrative four model calls per run, forty hosted runs consume 160 model calls per fully active workspace over four complete weeks. Actual cost and quota use depend on context growth, retries, reasoning tokens and provider units.

Use these formulas in an internal capacity report:

```text
estimated_daily_runs(route) = min(
  available_requests / conservative_calls_per_run,
  available_billable_units / conservative_units_per_run,
  any other provider/runtime bound
)

Legible contribution = net paid receipts
  - hosted settled costs - unresolved exposure reserve
  - infrastructure - support - refunds/FX - free-tier subsidy
```

Do not sum purported independent model quotas without verifying their scope. Budget a safety reserve and measure real p50/p95 calls, units and latency per successful workflow before increasing the Free allowance. Target an initial operator-approved paid inference exposure (e.g. $5–10/month) only after actual terms, billing and maximum charges are verified; default exposure is zero until configured. Do not require the founder to purchase OpenRouter credits or enter paid contracts merely to execute this plan.

## 8. Data model and API contracts

The following are proposed logical contracts, not final migration names. Inspect the tree and the separate integrations branch before assigning migration numbers; the last reviewed runtime migration was `010`. Do not reuse a Drizzle migration identifier from an unmerged branch. Generate additive migrations, record backfills and test upgrades from the baseline plus fresh installs.

### 8.1 Runtime-owned tables and columns

| Entity | Key fields / purpose |
| --- | --- |
| `runtime.provider_connections` | UUID, workspace, owner, provider ID, encrypted credential, encryption key version, nonce, non-secret validated account metadata, generation, state, creation/rotation/check/revocation timestamps; unique active connection per provider/workspace initially |
| `runtime.provider_connection_events` | Connection ID, workspace, actor, action, outcome, timestamp; metadata only; never secret material |
| `runtime.runs` (additive) | Funding mode, selected/pinned route descriptor, connection reference/generation if applicable, policy and catalogue revisions, safe public display fields; no plaintext credentials |
| `runtime.byok_usage_daily` | Workspace, UTC day, admitted run count; transactional reservation independent of existing hosted `usage_daily` |
| `runtime.provider_quota_windows` | Provider/account-scope alias, model/shared bucket, unit, period bounds, reserved and settled capacity; no provider account secret |
| `runtime.provider_attempts` or additive hosted ledger + BYOK ledger | Run, provider/model, funding mode, price/quota revisions, attempt ID, reserved units, actual units, sanitized state, estimated/settled micro-USD where applicable |
| Existing hosted anomaly ledger | Extend with provider/model and billable-unit evidence while retaining previous semantics and historical rows |
| Existing admission controls | Separate global maintenance and hosted-only billing safety controls after explicit compatibility review |

Use check constraints, uniqueness, foreign keys or validated lifecycle references as appropriate, composite indexes for workspace ownership and quota windows, and transactional advisory/row locks with documented lock ordering. Use fixed-size/validated integer accounting, not floats. A connection's ciphertext can be deleted without deleting historical runs; retain only non-secret descriptive history as permitted by the privacy policy. Do not introduce cascade deletion that accidentally destroys billing evidence or active checkpoints.

Preserve the previous hosted daily ledger for existing runs and weekly calculations. A migration must never reset historical Free allowances or convert previously held monetary reservations into zero. Explicitly mark legacy provider/model rows where provenance is known; label unknown provenance as legacy/unknown. Verify schema grants with the least-privilege application role, not the migration owner.

### 8.2 Web-facing contracts

| Proposed endpoint | Purpose / access |
| --- | --- |
| `GET /api/providers/catalog` | Safe model catalogue, funding modes and supported capabilities; filter by current eligibility |
| `GET /api/providers/connections` | Signed-in owner's connection metadata for current workspace only; private, no-store |
| `POST /api/providers/connections` | Connect or replace credential after authorization, CSRF/origin checks and rate limit; no key echoed |
| `POST /api/providers/connections/[id]/test` | Test owned connection using a bounded operation and explicit billing consent when needed |
| `DELETE /api/providers/connections/[id]` | Revoke owned connection; idempotent, no destructive effect on another workspace |
| `GET /api/playground/allowances` | Authoritative hosted weekly/daily and separate BYOK usage and reset; coarse provider availability only |
| Existing `POST /api/playground/token` | Issue current plan/funding permissions; never embed secret material; preserve legacy compatibility during cutover |

The Next.js endpoints proxy only explicitly scoped server-to-server credential/allowance operations to runtime. Do not expose a generic proxy or an unauthenticated direct credential API. Apply `Cache-Control: private, no-store` to responses that contain workspace data. All mutation responses have safe, stable error codes. Provider test results are bounded classifications, not raw upstream messages.

### 8.3 Run request and grant

Illustrative request fragment (names to be finalized against current schemas):

```json
{
  "request_id": "00000000-0000-4000-8000-000000000001",
  "funding_mode": "byok",
  "model_selection": {
    "provider_id": "openai",
    "model_id": "approved-model-id",
    "connection_id": "00000000-0000-4000-8000-000000000002",
    "fallback_policy": "none"
  }
}
```

For hosted Auto use `funding_mode: hosted_free` and a server-defined `auto` route identifier without a credential ID. The server resolves all credentials, prices, endpoints and limits; caller-supplied values cannot set them. Use strict enums and exact schemas; reject mixed or contradictory funding claims. The signed grant authorizes workspace and permissible mode(s), but a run's request fields remain untrusted until runtime validation. Connection-management grants are separately scoped and short lived; no raw key, ciphertext or arbitrary network URL may be signed into a browser token.

Extend the canonical idempotency digest to cover the selected funding mode, route intent and normalized graph. A same-ID replay returns the already admitted run even if provider quota is now exhausted or the connection was later removed; it never redispatches a completed call or acquires a new allowance. An actual new model call during recovery revalidates the pinned connection and provider eligibility.

### 8.4 Error and event contracts

| Code | Suggested handling |
| --- | --- |
| `hosted_quota_exhausted` | 429 before admission; show next UTC reset |
| `byok_platform_quota_exhausted` | 429 before admission; show platform fair-use reset, not provider billing advice |
| `provider_capacity_exhausted` | Retryable 429/503 as appropriate; show available authorized alternatives or replay |
| `provider_rate_limited` | Respect documented retry window; no funding change |
| `connection_missing`, `connection_invalid`, `connection_revoked` | Request reconnection or new run selection; no hosted fallback |
| `unsupported_model_capability` | Reject before admission if possible; explain what capability is required |
| `hosted_budget`, `billing_reconciliation_required` | Preserve hold, stop relevant dispatch and show safe action |
| `admissions_paused` | Existing maintenance behavior; preserve historical read and approval routes |
| `provider_response_invalid` | Bounded safe failure; never execute malformed tool requests |

Add versioned event fields for `funding_mode`, `requested_provider/model`, `served_provider/model`, `attempt_id`, `attempt_outcome`, `usage_status` and sanitized fallback category. Preserve compatibility with legacy SSE consumers and historical events. Do not echo provider exception bodies, tokens used as credentials, arbitrary URLs, or raw reasoning payloads. Add structured operator-only diagnostics with bounded metadata and retention limits.

## 9. Implementation sequence — atomic tasks

**Workflow:** use a locally created implementation branch if the founder later authorizes implementation. This document is a proposal only; do not commit, push, deploy, contact providers, create accounts, spend money or edit private strategy documents simply because the plan exists. Pin the actual starting revision, inspect `web/AGENTS.md`, check the working tree, and protect unrelated changes. Separate changes into reviewed, buildable slices; each task requires evidence and a go/no-go verdict before proceeding to the next release gate.

### T0 — Baseline and product decisions

- Dependencies: none. Risk: low.
- Confirm current branch SHA, inspect existing integrations work separately, inventory model invocations, token grants, current ledgers, exports and migration numbers. Record any baseline failures; do not hide skips.
- Confirm BYOK availability on Free, proposed fair-use caps, Wave A and explicit selection/fallback behavior. Verify legal/operational candidates using the clearance register. No production provider enabled yet.
- Reproduce current DB-backed runtime and web test suites, lint and production build using disposable resources. Record exact results and test DB identifiers.
- **Acceptance:** reviewed baseline and product choices recorded; all known regressions documented; no secrets copied into the repo.

### T1 — Provider-neutral request and response contract

- Dependencies: T0. Risk: high.
- Touchpoints: `runtime/app/model_requests.py`, `runtime/app/config.py`, `runtime/app/builder.py`, `runtime/app/demos/governed_agent.py`, new `runtime/app/providers/` package and tests.
- Extract typed request/response, route registry and OpenAI-compatible adapter around current behavior. Keep default mock fixtures working; preserve timeout, cancellation, response bounds, tool validation and safe error semantics. Keep NVIDIA configuration usable only as an explicitly configured development/authorized legacy route during migration.
- Establish server-owned endpoints and capability checks; reject arbitrary provider IDs, URLs and unsupported models. Preserve existing fallback behavior only in explicitly allowed legacy fixtures.
- **Acceptance:** unchanged seeded workflow and approval/recovery results on fixtures; fake adapters prove consistent normalized tool requests, text and usage; existing model tests pass; no real model traffic required.

### T2 — Funding modes and transactional quota admission

- Dependencies: T1. Risk: high.
- Touchpoints: runtime schema/migrations, `runtime/app/runs.py`, `runtime/app/auth.py`, `web/lib/entitlements.ts`, token route and tests.
- Introduce explicit funding mode, server-side authorization, independent BYOK admission usage and versioned idempotency digest. Preserve existing Free weekly and verified Pro daily accounting, plan-change behavior and old signed token compatibility. Add shared platform capacity checks across modes.
- Add safe allowance endpoint and canonical quota presentation. Handle no active connection before consuming a BYOK slot.
- **Acceptance:** hosted tenth/eleventh weekly boundary unchanged; BYOK admissions never alter hosted usage; mixed-mode and cross-workspace requests rejected; concurrent final-slot tests, legacy replay, restart and downgrade cases pass with real PostgreSQL.

### T3 — Encrypted BYOK connection lifecycle

- Dependencies: T1–T2. Risk: critical.
- Touchpoints: new runtime credential service, runtime-owned migrations, web server routes/actions, `web/lib/runtime-token.ts`, environment configuration, tests.
- Implement scoped grants, internal origin, connection metadata API, authenticated encryption, create/test/replace/revoke and actor-scoped audit records. Start with synthetic keys and fake provider responses. Protect metadata/list operations as well as mutation and dispatch.
- Add credential rotation/revocation rules, management rate limiting, explicit test-cost consent and safe errors. Review egress and log/trace redaction. Verify backup and deletion implications.
- **Acceptance:** ciphertext cannot be transplanted across connections/workspaces; revoked key cannot dispatch after recovery; cross-tenant attempts fail; no API key appears in DB plaintext, browser response, localStorage, export, SSE, checkpoints, JWT/grant or logs. Negative canary tests cover create, test, replace, run and error paths.

### T4 — Hosted provider quota and money reservations

- Dependencies: T1–T2. Risk: critical.
- Touchpoints: `runtime/app/hosted_budget.py`, ledger migrations, router, model adapters, admission and budget tests.
- Implement provider-scope capacity windows and exact verified-zero versus verified-paid tariffs. Reserve all applicable capacity/cost dimensions before dispatch, in one consistent transaction and lock order; preserve old holds. Track provider account aliases and model identity without storing credentials.
- Extend settlement/anomaly evidence to provider units and pricing revisions. Distinguish global maintenance and hosted-only budget stops. Ensure the BYOK path does not bypass shared runtime bounds or use the hosted account.
- **Acceptance:** fixture tests demonstrate zero-priced routes still have quota checks, missing price cannot dispatch, automatic-overage routes require budget, concurrent capacity contention has one correct winner, fallback consumes its own reservation, unknown usage remains held, every cap is independently tested, and overrun evidence survives restart. No hidden billable requests.

### T5 — Wave A adapters and routing

- Dependencies: T1–T4. Risk: high.
- Implement OpenAI, Groq and OpenRouter with explicitly scoped compatible routes. Implement OpenAI Responses support only for selected models requiring it; verify both direct and gateway behaviors. Start with operator-approved catalogue entries disabled by default.
- Wire hosted Auto to approved routes, and BYOK to the selected active connection. Honor upstream routing constraints, actual model identity, compatible capabilities, context and deadline. Retain policy engine ownership of approval decisions.
- **Acceptance:** model fixture tests cover protocol-specific request/response and error behavior; tool approval, malicious mock tool output, rejection, editing and restart produce equivalent safety outcomes; one bounded fallback only, same funding source, no tool-effect duplication. Live smoke is separately authorized and recorded; failure leaves route disabled.

### T6 — Provider dashboard and playground integration

- Dependencies: T2–T5. Risk: high.
- Touchpoints: `web/app/dashboard/`, navigation, `web/components/builder/flow/agent-fields.tsx`, LLM node inspector, run dock, `web/lib/builder/schema.ts`, `web/lib/run-client.ts`, local draft store and UI tests.
- Add provider settings, connection flow, secure password-style input, official setup links, status and removal actions. Add funding selector and capability-filtered model picker for both Agent and LLM nodes. Remove stale NIM default messaging.
- Persist only portable route preferences in workflow drafts; keep connection bindings workspace-local, separately from exported bundles. Imported BYOK graphs must be rebound explicitly to a local connection. Existing drafts with model `null` migrate to approved hosted Auto; explicit legacy model strings become unresolved until mapped/confirmed, never silently switch a user to paid inference.
- Show real allowance/reset and provider capacity states, safe errors, explicit fallback disclosures and accessible interaction at mobile/desktop widths.
- **Acceptance:** guest edit, signed-in hosted run, BYOK connect/select/run/remove, exhausted hosted allowance with BYOK alternative, invalid/revoked key, quota reset display and disabled routes pass browser tests. No key survives input submission in persisted state or appears in network responses.

### T7 — Traces, historical source and replay compatibility

- Dependencies: T5–T6. Risk: high.
- Touchpoints: `runtime/app/workflow_source.py`, run event projection, checkpoints, `web/components/console/`, run details and source pages, export and historical tests.
- Record safe route/funding/attempt data and normalized usage. Preserve existing author-only paid source reveal and byte stability for old snapshots. New snapshots use environment placeholders and local provider configuration, with dependency versions for the supported adapter. Keep hosted secrets and credential binding IDs out of portable JSON/Python exports.
- Ensure missing/discontinued models are displayed honestly; replay does not make model requests. Do not silently rewrite historical artifacts. If local parity cannot be implemented for an adapter, disable its new Python export with a truthful reason until supported rather than generating broken or unsafe code.
- **Acceptance:** exact historical source still passes previous paid/downgrade matrix; new snapshots run on a clean interpreter against a fake endpoint with a user-supplied key; canary secret scans pass; SSE resume and approval restart preserve route state and funding mode without exposing credentials.

### T8 — Wave B and later providers (independent slices)

- Dependencies: T1–T7 and observed demand. Risk: high per adapter.
- Implement Anthropic Messages, Gemini native API, DeepSeek and Cloudflare separately. Verify special tool continuation state, token accounting, region constraints and Cloudflare service units. Native adapters must not require loosening policy enforcement.
- Add Mistral, xAI, Z.ai and other hosts only after demand and clearance. Each provider is separately feature-gated; unsupported models remain hidden or clearly unavailable.
- **Acceptance:** each new adapter independently passes the complete capability, security, quota, export and recovery matrix before being visible as available. Customer demand determines order; never wait for the entire provider list to launch a validated Wave A beta.

### T9 — Integrated staging, operational sign-off and pilot

- Dependencies: T1–T7 for Wave A; T8 only for providers being enabled. Risk: critical.
- Run all local suites, fixture browser journeys and existing three-run overlap verification. Test migrations on fresh and upgraded disposable/staging databases and validate least-privilege grants. Record exact CI artifact SHA; rehearse drain, restore and rollback with both schema and quota protocols.
- With separate owner authorization, verify actual provider terms/keys, account quota scopes, rates, data policies, exact model compatibility, real usage reconciliation and controlled small spend. Use synthetic data. Never infer real provider support from fake response fixtures.
- Start invitation-only with a small operator-configured cohort and approved provider routes; record opt-in activation, modified workflows, meaningful return, provider usage and cost without raw prompts. Review issues before broadening capacity.
- **Acceptance:** founder, runtime operator, privacy/security owner and schema/release operator explicitly sign off; no public hosted route enabled with an unresolved material blocker. Paid checkout remains a separate release.

## 10. Test matrix and acceptance gates

| Area | Required evidence |
| --- | --- |
| Existing behavior | DB-backed runtime/web suites; approval before effect; same-ID retry; run recovery; historical source; guardrail checks; mobile/desktop journey |
| Provider contract | Tool calling, multiple turns, structured arguments, invalid/empty response, finish reasons, usage fields, context limits and protocol-specific continuation |
| Funding separation | Hosted vs BYOK ledger isolation, explicit model choice, no cross-mode fallback, disabled paid overage, unsupported/unknown tariff denial |
| Admission | UTC week/day rollover, plan change, legacy tokens, same-ID replay, cross-workspace isolation, concurrent final slot, global shared run capacity |
| Security | Authentication and purpose-scoped grants, CSRF/origin, cross-tenant connection CRUD and dispatch, ciphertext AAD, key rotation and deletion, SSRF/redirect rejection, log canaries |
| Cost | Zero/paid/unknown tariff matrix; independent per-run/workspace/global caps; quota units; retry/fallback holds; anomaly and duplicate settlement; month rollover |
| Reliability | 429/5xx/network timeout, invalid key, provider disable, cancellation, time budgets, resume after restart and connection revocation; no duplicate tool effect |
| UX | Guest preview; connect/test/replace/remove; hosted exhaustion; BYOK selection; explicit fallback notice; accessible errors and reset guidance |
| Export | Legacy source bytes unchanged; new source contains no key/connection binding; clean local execution with user's own environment; import requires rebind |
| Operations | Fresh/upgrade migrations, operator switches, backup/restore, least-privilege grants, matching web/runtime artifacts and exact-SHA CI |

Suggested baseline commands (from relevant directory, using disposable `legible_test` and current repository instructions):

```bash
# runtime/
python migrate.py
python -m pytest tests -q
python scripts/verify_three_runs.py --fixture

# web/
pnpm db:migrate
pnpm test
pnpm lint
pnpm build
pnpm check:homepage-css
```

Add dedicated suites for adapter contracts, connection security, funding admission, provider quota accounting and multi-provider recovery. Execute the existing Playwright production journey, historical source and recovery scripts at 1440 and 390 px plus the new BYOK/hosted flows. Require integration tests to actually run against a disposable DB, not silently skip. Use fake providers and synthetic keys by default; a separate opt-in live smoke requires owner approval and explicit cost bounds.

Include mutation checks: deliberately remove a tenant constraint, disable a hosted cap, allow a cross-funding fallback, or allow an unknown tariff in a disposable code copy. The corresponding test must fail. Never run mutation tests or seed scripts against production.

## 11. Rollout, rollback and incident procedures

### Rollout

1. Confirm current baseline and all required additive schema migrations. Verify that encrypted credential tables and monetary records are backed up under the approved policy; test restoration on isolated resources.
2. Close new admissions on the existing global drain switch while keeping streams, history and approval decisions accessible. Drain old workers before allowing new funding/quota semantics. Do not mix old and new writers with incompatible accounting.
3. Apply migrations as schema owner; validate runtime and web role grants. Deploy matching runtime first, accepting only supported old/new grants as explicitly tested. Deploy matching web after runtime verification.
4. Keep new provider integrations disabled by default. Enable only fixture/test routes on isolated staging; verify no unexpected secret disclosure and no account/ledger leakage.
5. Enable a small approved hosted route and separately enable BYOK for invited users only after all clearance gates. Keep paid fallback disabled unless the founder explicitly authorizes it. Monitor usage, quota, errors, queue/latency, holds and anomalies.
6. Expand only with real evidence of successful customer runs, recurring use and acceptable inference/runtime costs. Revalidate provider terms and model catalogue whenever they change.

### Rollback

- Close new admissions and new model dispatch where relevant. Preserve existing approvals and read routes only if the rollback build is compatible with their security and schema semantics.
- Restore matching known-good runtime/web artifacts with additive schema retained. Never roll back to a build that can accidentally use a BYOK key as a hosted key, ignore revocation, reopen billing-unsafe admissions or expose source/credential bytes.
- If no compatible older artifact can safely read new records, keep inference closed and deploy a reviewed forward fix. Do not delete quota/attempt/hold/credential records to force rollback.
- Document how to disable individual routes, disable hosted inference while leaving safe BYOK enabled, rotate operator keys, reconcile anomalies, revoke user connections and communicate incidents.

### Monitoring

| Metric | Initial action |
| --- | --- |
| Provider quota utilization by scope | Throttle before external limit, mark capacity unavailable honestly |
| Hosted reserved vs settled spend and outstanding holds | Investigate unexplained divergence; do not release unknown exposure automatically |
| Billed-unit anomalies or unauthorized charge | Pause affected hosted traffic, reconcile provider evidence before reopening |
| Invalid key / auth errors | Inform affected user, never retry with another funding source |
| 429, 5xx, timeout and fallback rate | Review provider health and adjust approved route priorities |
| p95 admission, first event, model latency, DB lock waits | Compare with staging targets; investigate saturation before scale-out |
| Tool-policy violations, duplicate effects, credential leak canaries | Security incident; stop affected paths and investigate immediately |
| Activated users, own-workflow completions, seven-day returns | Measure actual product value; use minimal opt-in records |

## 12. Commercial positioning and non-goals

The value proposition is **build, test and govern agents with the provider you choose**. Users who do not have a key can start with Legible's sponsored/authorized Free inference; developers who have their own provider account can continue without consuming the shared hosted pool.

BYOK should initially reduce friction and inference subsidy. Do not present it as a way to bypass the provider's limits, or market unverified models or allowances. Keep exact current supported providers visible and distinguish a Free Legible plan from a provider's own free or paid plan. Charge for independently valuable features (readable exports, reusable evaluations, saved workflows, collaboration, advanced policies), not for a false promise of unlimited inference. Reassess the proposed paid sixty-run/day allowance once actual costs and willingness to pay are measured. Paddle checkout, invoices and paid entitlements remain governed by the existing commercial release decision.

Out of scope: arbitrary hosted MCP endpoints or external writes, customer-uploaded executable code, enterprise SSO, self-hosted model deployment, custom provider URL proxy, a model marketplace, consumer account/session-token integrations, and a full subscription launch. Do not turn provider diversification into another months-long platform rewrite; Wave A and one independently useful workflow are the near-term target.

## 13. Founder decisions and open blockers

| Decision / blocker | Proposed resolution | Must be confirmed before |
| --- | --- | --- |
| BYOK on Free | Yes, with independent fair-use limits | Product contract implementation |
| Initial BYOK fair-use allowance | 30/day/workspace as a configurable beta hypothesis | Public UI and entitlement policy |
| Hosted provider permission | Groq first candidate; Cloudflare/OpenRouter supplementary; no NIM developer-trial production use | Any real hosted customer traffic |
| Exact model IDs and quota/rate scopes | Verify current catalogue, account limits and actual response semantics; do not rely on previous research alone | Enabling each route |
| Native adapter order | Wave A OpenAI/Groq/OpenRouter; then Anthropic/Gemini/DeepSeek/Cloudflare by demand and clearance | Each adapter release |
| Paid overage budget | Zero by default; optional $5–10/month experiment only with explicit operator approval and verified maximum exposure | Any paid fallback |
| Credential encryption and hosting | Runtime-owned encrypted storage, protected server-to-server channel; choose actual KMS/key-management and ingress implementation | Storing real user API keys |
| Privacy and terms | Provider-specific disclosure and approved retention/deletion policy | Public beta and user credential collection |
| Export value | Keep historical entitlement and add safe provider-aware local execution; readable project export remains roadmap | Advertising new provider export |
| Billing | Keep disabled; separate merchant, demand and unit-economic gates | Paid pilot |

## 14. References and evidence boundaries

### Repository (pinned baseline)

- [Runtime configuration](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/runtime/app/config.py)
- [Model requests](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/runtime/app/model_requests.py)
- [Hosted budget ledger](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/runtime/app/hosted_budget.py)
- [Run admission and recovery](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/runtime/app/runs.py)
- [Entitlements](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/web/lib/entitlements.ts)
- [Agent model fields](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/web/components/builder/flow/agent-fields.tsx)
- [Workflow source export](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/runtime/app/workflow_source.py)
- [V1 release evidence](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/docs/release/v1-finalization.md)
- [Commercial launch decision](https://github.com/Hamza-Lakehayli/Legible-AI-playground/blob/cf749b12ab7e9975c58236dc23601091e904f8ef/docs/release/commercial-launch.md)

### Provider references to verify during T0 and before enabling routes

- [Groq rate limits](https://console.groq.com/docs/rate-limits), [acceptable use](https://console.groq.com/docs/legal/ai-policy), [model documentation](https://console.groq.com/docs/models).
- [Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/), [model catalogue](https://developers.cloudflare.com/workers-ai/models/).
- [OpenRouter free models](https://openrouter.ai/collections/free-models), [documentation](https://openrouter.ai/docs), [terms](https://openrouter.ai/terms).
- [Z.ai pricing](https://docs.z.ai/guides/overview/pricing), [documentation](https://docs.z.ai/).
- [Gemini API terms](https://ai.google.dev/gemini-api/terms), [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).
- Direct-provider onboarding links are listed in Section 3.2. Verify current official URLs, terms and model/API compatibility at implementation time.

**Evidence boundary:** this plan is based on the latest repository revision checked for this request and earlier provider research. It is not a new authenticated account quota inspection, legal approval, paid-provider contract, live benchmark or executed security audit. The proposed quotas, delivery order, funding rules, data model and architecture are design decisions for founder review, not existing implemented features. No provider credentials were requested, no payments made, and no repository modifications, commits or pushes were performed. The Markdown is a standalone download.
