# Commercial launch decision

**Free only.** No public price or checkout until demand, costs, merchant approval, and the payout route are verified. The Free allowance is 10 hosted runs per workspace per calendar week (Monday reset at 00:00 UTC); measure its subsidy before widening the rollout.

## Morocco: proposed route

| Decision | Evidence and gate |
|---|---|
| Paddle for recurring SaaS | Morocco is absent from [Paddle's unsupported seller list](https://www.paddle.com/help/legal/sanctions/which-countries-are-supported-by-paddle). Owner approval, domain review, the AI use case, and an enabled payout account are unverified. |
| Receiving funds | Paddle [lists](https://www.paddle.com/help/manage/get-paid/when-and-how-do-i-get-paid) monthly payouts at a minimum $100 threshold, via wire or Payoneer. Confirm eligible business/individual status, account and receiving currency, intermediary/FX costs, and documentary requirements with the Moroccan bank. The repo stores none of the documents or credentials. Record sandbox success, live approval, and the first settled payout separately. |
| Rejected for this launch | Neither [direct Stripe](https://stripe.com/global) nor [Polar seller payouts](https://polar.sh/docs/merchant-of-record/supported-countries) list Morocco. [Lemon Squeezy](https://www.lemonsqueezy.com/blog/saying-goodbye-to-lemon-squeezy) no longer accepts new signups and is closing March 31, 2027. Verify sources again before attempting onboarding. |
| Consulting | The site shows illustrative scopes. If the owner accepts inquiries later, confirm local invoicing requirements and take payment against a separately agreed scope by invoice/bank transfer. Keep it outside [Paddle's software checkout](https://www.paddle.com/help/start/intro-to-paddle/what-am-i-not-allowed-to-sell-on-paddle). |

Missing owner evidence: approved merchant and bank route, support inbox, customer terms, privacy/refund/cancellation URLs, live domain, legitimate settlement reconciliation. In the meantime use the Free beta, rather than integrating a second processor.

## Price worksheet (USD)

At the published [Paddle rate](https://www.paddle.com/pricing), a $9 base transaction yields `9 − (0.05 × 9 + 0.50) = $8.05` before refund losses, payout/FX, infrastructure, model usage or support. The proposed 60/day × 30 days yields 1,800 runs. With all other costs assumed zero, `8.05 / 1800 ≈ $0.00447` is a break-even ceiling, not a model cost.

| Scenario | Run estimate | Cost method / current evidence |
|---|---:|---|
| Typical paid workspace | Observed median monthly usage, unavailable | Sum input/output token rates for each call at the model actually used; include the cost of charged attempts that later fall back. |
| Heavy paid workspace | Observed p95 monthly usage, unavailable | Use observed per-run token/turn distributions and model fallback frequencies; price long-tail usage separately. |
| Full paid allowance | 1,800/mo | Multiply the plausible heavy per-run cost by 1,800, then subtract support, refund losses, payout/FX, share of VM/DB and Free subsidy from $8.05. |
| Full Free allowance | 40 per four complete UTC weeks | A calendar month can intersect up to six weekly windows (up to 60 runs if each intersecting window’s full allowance is used inside that month). Use observed timing and workspace activity when budgeting the subsidy. |

Per call: `(input tokens × input rate per million + output tokens × output rate per million) / 1,000,000`. Add retry and fallback calls using their own rates. Per workspace contribution: `net receipts − measured inference − allocated fixed costs − refund/FX/support reserve − allocated Free subsidy`. Enter current production-eligible prices, limits and terms for both models, average VM/DB bill, and measured costs from staging use; no production-rate or vendor cost has been inferred from fixture tokens. Personal provider keys are not part of this release and are excluded from the scenario.

Pilot demand gate: interview five target developers after they complete the refund workflow. Record whether they return without prompting and whether they ask to pay for more hosted runs at the test price. Proceed to a priced pilot only after two independent requests to pay and positive contribution at the advertised allowance. There are currently no interviews or production cost samples in the evidence; `$9` stays a hypothesis.

## Separate paid release acceptance contract

Status: **no-go**. Build this as a new, independently reviewed change set after the Free release and the merchant/price gates above. Recorded Python reveal is reserved for verified paid authors. The current repository has a subscription mirror and event ledger, but it does not have checkout, a webhook receiver or a customer portal.

1. **Checkout and portal:** Require a signed-in workspace owner for each action. The server resolves the workspace from the session, creates checkout for one configured recurring SaaS price, and attaches a server-issued correlation to that workspace. Scope the portal to the same provider customer and workspace. Public pricing cannot enable itself; use a server-side switch for new checkout only. Disabling it must preserve portal access, existing entitlements, and webhook processing.
2. **Data and provisioning:** Extend `web/lib/db/schema.ts` with additive, provider-specific identifiers and a provider/event uniqueness rule. Keep historical Polar identifiers. `web/actions/auth.ts` already inserts a Free row, and `getEntitlements` currently reads one row per workspace; audit duplicates before adding a uniqueness constraint, and update the existing workspace row inside a transaction. Never grant a plan just because a browser arrives at the checkout return URL. Verify signature against the raw body before parsing and atomically persist a unique event and its entitlement effect. Resolve out-of-order notifications against authoritative subscription state without letting older events overwrite newer state; reconcile missed/conflicting updates. Keep sandbox IDs, signing secrets and events separate from live ones.
3. **Customer states:** Activation and successful renewal keep the agreed allowance. A scheduled cancellation keeps access through the paid period; effective cancellation returns to Free. Define and test the duration of any dunning grace period from the provider's retry lifecycle before promising it. A failed charge or refund is not itself proof of subscription cancellation: reconcile the actual provider state and apply the reviewed refund terms. Provide clear support, receipt, portal and cancellation links.

| Acceptance scenario | Required outcome |
|---|---|
| Subscribe in sandbox | Success redirect alone changes nothing. A verified activation updates one workspace; the next signed run token has the agreed new allowance. |
| Invalid signature, wrong workspace/price, sandbox event delivered to live | Reject; no paid entitlement or duplicate subscription is created. |
| Repeated, concurrent or out-of-order notifications | One effect, no grant regression, retry-safe ledger, and a reconciliation path for missing events. |
| Renewal / failed charge / refund / conflicting subscription | Recorded provider state and agreed billing policy determine the current allowance; mismatches are surfaced for reconciliation. |
| Cancel in the customer portal | Works without operator intervention, retains access until the paid period ends if scheduled, then reverts to Free; disabling new checkout does not disable this path. |

Run database-backed `pnpm test` and the full [Paddle sandbox flow](https://developer.paddle.com/build/go-live-checklist/) before seeking live approval. Reconcile the first legitimate payout after settlement. None of the payment or payout scenarios has been run in the current implementation.
