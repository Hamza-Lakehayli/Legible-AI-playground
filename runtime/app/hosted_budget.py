"""Database-backed reservations for hosted calls. Unknown billable usage stays held."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from .model_requests import HostedBudgetError

BUDGET_LOCK = 0x4C454749424C4511
_TOKEN_SCALE = 1_000_000


def _microusd(input_tokens, output_tokens, input_rate, output_rate):
    return (input_tokens * input_rate + output_tokens * output_rate + _TOKEN_SCALE - 1) // _TOKEN_SCALE


@dataclass(frozen=True)
class Price:
    input_microusd_per_million: int
    output_microusd_per_million: int
    max_billable_input_tokens: int
    max_billable_output_tokens: int

    def __post_init__(self):
        values = vars(self).values()
        if any(type(value) is not int or not 0 < value <= 10**9 for value in values):
            raise ValueError("Unsupported rate configuration")

    def cost(self, input_tokens, output_tokens):
        return _microusd(input_tokens, output_tokens, self.input_microusd_per_million,
                         self.output_microusd_per_million)


@dataclass(frozen=True)
class Reservation:
    pool: object
    attempt_id: UUID
    price: Price

    async def settle(self, usage):
        if not isinstance(usage, dict):
            return
        counts = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if not all(type(value) is int and value >= 0 for value in counts):
            return
        if counts[0] > self.price.max_billable_input_tokens or counts[1] > self.price.max_billable_output_tokens:
            # The rate assumptions were violated. Stop subsequent paid calls
            # until the operator has reconciled the provider and ledger.
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", BUDGET_LOCK)
                    await conn.execute("UPDATE runtime.admission_control SET accepting=false, billing_safe=false")
            raise HostedBudgetError("Hosted billing is paused pending usage reconciliation.")
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE runtime.hosted_model_attempts SET settled_microusd=$2, input_tokens=$3, output_tokens=$4
                   WHERE id=$1 AND settled_microusd IS NULL""",
                self.attempt_id, self.price.cost(*counts), *counts,
            )


async def reserve_attempt(pool, settings, run_id, owner, model, requested_max_tokens):
    try:
        price = Price(**settings.hosted_model_rates[model])
        if type(requested_max_tokens) is not int or not 0 < requested_max_tokens <= price.max_billable_output_tokens:
            raise ValueError
        limits = (settings.hosted_run_budget_microusd, settings.hosted_workspace_month_budget_microusd,
                  settings.hosted_global_month_budget_microusd)
        if not all(0 < limit <= 10**15 for limit in limits):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise HostedBudgetError("Hosted model pricing or limits are not configured.") from None

    # The operator must verify these bounds against the provider contract.
    # The full model ceiling includes provider-side overhead and reasoning tokens.
    reserve = price.cost(price.max_billable_input_tokens, price.max_billable_output_tokens)
    attempt_id = uuid4()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", BUDGET_LOCK)
            if await conn.fetchval("SELECT billing_safe FROM runtime.admission_control") is not True:
                raise HostedBudgetError("Hosted billing is paused pending usage reconciliation.")
            scope = await conn.fetchrow(
                """SELECT workspace_id, date_trunc('month', clock_timestamp() AT TIME ZONE 'UTC')::date AS month
                   FROM runtime.runs WHERE id=$1 AND worker_id=$2 AND lease_until > clock_timestamp()
                   AND status='running' FOR UPDATE""", run_id, owner,
            )
            if scope is None:
                raise HostedBudgetError("The run no longer owns permission to call the model.")
            run_total = await conn.fetchval(
                """SELECT coalesce(sum(coalesce(settled_microusd, reserved_microusd)),0)
                   FROM runtime.hosted_model_attempts WHERE run_id=$1""", run_id,
            )
            month_totals = await conn.fetchrow(
                """SELECT coalesce(sum(cost) FILTER (WHERE workspace_id=$2),0) AS workspace,
                          coalesce(sum(cost),0) AS global
                   FROM (SELECT workspace_id, coalesce(settled_microusd,reserved_microusd) AS cost
                         FROM runtime.hosted_model_attempts WHERE month=$1) attempts""", scope["month"], scope["workspace_id"],
            )
            if any(total + reserve > limit for total, limit in zip(
                (run_total, month_totals["workspace"], month_totals["global"]), limits,
            )):
                raise HostedBudgetError("Hosted model budget reached. Try a smaller run or contact support.")
            await conn.execute(
                """INSERT INTO runtime.hosted_model_attempts
                   (id,run_id,workspace_id,month,model,reserved_microusd) VALUES ($1,$2,$3,$4,$5,$6)""",
                attempt_id, run_id, scope["workspace_id"], scope["month"], model, reserve,
            )
    return Reservation(pool, attempt_id, price)
