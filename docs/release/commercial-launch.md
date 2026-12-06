# Commercial launch decision

**Free only.** No public price or checkout until demand, costs, merchant approval, and the payout route are verified. Keep the approved daily Free limit at 15 per workspace; measure the cost of subsidizing it before widening the rollout.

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
| Full Free allowance | 450/mo | Same hosted per-run cost without subscription revenue. Multiply by the expected number of active Free workspaces to budget subsidy. |

Per call: `(input tokens × input rate per million + output tokens × output rate per million) / 1,000,000`. Add retry and fallback calls using their own rates. Per workspace contribution: `net receipts − measured inference − allocated fixed costs − refund/FX/support reserve − allocated Free subsidy`. Enter current production-eligible prices, limits and terms for both models, average VM/DB bill, and measured costs from staging use; no production-rate or vendor cost has been inferred from fixture tokens. Personal provider keys are not part of this release and are excluded from the scenario.

Pilot demand gate: interview five target developers after they complete the refund workflow. Record whether they return without prompting and whether they ask to pay for more hosted runs at the test price. Proceed to a priced pilot only after two independent requests to pay and positive contribution at the advertised allowance. There are currently no interviews or production cost samples in the evidence; `$9` stays a hypothesis.
