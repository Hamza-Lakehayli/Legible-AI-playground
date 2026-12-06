"""Database-backed reservations for hosted calls. Unknown billable usage stays held."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from .model_requests import HostedBudgetError

BUDGET_LOCK = 0x4C454749424C4511
_TOKEN_SCALE = 1_000_000
_MAX_RECORDED_TOKENS = 2**63 - 1
_RECONCILIATION_MESSAGE = "Hosted billing is paused pending usage reconciliation."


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
        counts = tuple(
            value if type(value) is int and value >= 0 else None
            for value in (usage.get("prompt_tokens"), usage.get("completion_tokens"))
        )
        if counts == (None, None):
            return
        exceeded = tuple(count is not None and count > ceiling for count, ceiling in zip(
            counts, (self.price.max_billable_input_tokens, self.price.max_billable_output_tokens),
        ))
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", BUDGET_LOCK)
                prior = await conn.fetchrow(
                    "SELECT input_tokens, output_tokens FROM runtime.hosted_model_attempts WHERE id=$1 FOR UPDATE",
                    self.attempt_id,
                )
                if prior is None:
                    raise HostedBudgetError("Hosted model usage could not be recorded.")
                anomaly = await conn.fetchrow(
                    "SELECT input_exceeded, output_exceeded FROM runtime.hosted_budget_anomalies WHERE attempt_id=$1",
                    self.attempt_id,
                )
                anomalous = any(exceeded) or anomaly is not None
                if anomalous:
                    observed = tuple(
                        max((value for value in (count, prior[field]) if value is not None), default=None)
                        for count, field in zip(counts, ("input_tokens", "output_tokens"))
                    )
                    if anomaly is not None:
                        exceeded = (exceeded[0] or anomaly["input_exceeded"], exceeded[1] or anomaly["output_exceeded"])
                    await self._record_anomaly(conn, observed, exceeded)
                elif None not in counts:
                    await conn.execute(
                        """UPDATE runtime.hosted_model_attempts SET settled_microusd=$2, input_tokens=$3, output_tokens=$4
                           WHERE id=$1 AND settled_microusd IS NULL""",
                        self.attempt_id, self.price.cost(*counts), *counts,
                    )
        if anomalous:
            raise HostedBudgetError(_RECONCILIATION_MESSAGE)

    async def _record_anomaly(self, conn, counts, exceeded):
        bounded = tuple(min(value, _MAX_RECORDED_TOKENS) if value is not None else None for value in counts)
        overflow = tuple(value is not None and value > _MAX_RECORDED_TOKENS for value in counts)
        await conn.execute(
            """INSERT INTO runtime.hosted_budget_anomalies AS prior (
                   attempt_id, input_ceiling, output_ceiling, input_rate_microusd_per_million,
                   output_rate_microusd_per_million, observed_input_tokens, observed_output_tokens,
                   input_exceeded, output_exceeded, input_overflow, output_overflow
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
               ON CONFLICT (attempt_id) DO UPDATE SET
                   observed_input_tokens=greatest(prior.observed_input_tokens,excluded.observed_input_tokens),
                   observed_output_tokens=greatest(prior.observed_output_tokens,excluded.observed_output_tokens),
                   input_exceeded=prior.input_exceeded OR excluded.input_exceeded,
                   output_exceeded=prior.output_exceeded OR excluded.output_exceeded,
                   input_overflow=prior.input_overflow OR excluded.input_overflow,
                   output_overflow=prior.output_overflow OR excluded.output_overflow""",
            self.attempt_id, self.price.max_billable_input_tokens, self.price.max_billable_output_tokens,
            self.price.input_microusd_per_million, self.price.output_microusd_per_million,
            *bounded, *exceeded, *overflow,
        )
        await conn.execute("UPDATE runtime.admission_control SET accepting=false, billing_safe=false")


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
                raise HostedBudgetError(_RECONCILIATION_MESSAGE)
            scope = await conn.fetchrow(
                """SELECT workspace_id, date_trunc('month', clock_timestamp() AT TIME ZONE 'UTC')::date AS month
                   FROM runtime.runs WHERE id=$1 AND worker_id=$2 AND lease_until > clock_timestamp()
                   AND status='running' FOR UPDATE""", run_id, owner,
            )
            if scope is None:
                raise HostedBudgetError("The run no longer owns permission to call the model.")
            totals = await conn.fetchrow(
                """WITH applicable AS (
                       SELECT attempt.run_id, attempt.workspace_id, attempt.month,
                              CASE WHEN anomaly.attempt_id IS NOT NULL THEN attempt.reserved_microusd
                                   ELSE coalesce(attempt.settled_microusd,attempt.reserved_microusd) END AS cost
                       FROM runtime.hosted_model_attempts AS attempt
                       LEFT JOIN runtime.hosted_budget_anomalies AS anomaly ON anomaly.attempt_id=attempt.id
                       WHERE attempt.month=$1 OR attempt.run_id=$3
                   )
                   SELECT coalesce(sum(cost) FILTER (WHERE run_id=$3),0) AS run,
                          coalesce(sum(cost) FILTER (WHERE month=$1 AND workspace_id=$2),0) AS workspace,
                          coalesce(sum(cost) FILTER (WHERE month=$1),0) AS global
                   FROM applicable""",
                scope["month"], scope["workspace_id"], run_id,
            )
            if any(total + reserve > limit for total, limit in zip(
                (totals["run"], totals["workspace"], totals["global"]), limits,
            )):
                raise HostedBudgetError("Hosted model budget reached. Try a smaller run or contact support.")
            await conn.execute(
                """INSERT INTO runtime.hosted_model_attempts
                   (id,run_id,workspace_id,month,model,reserved_microusd) VALUES ($1,$2,$3,$4,$5,$6)""",
                attempt_id, run_id, scope["workspace_id"], scope["month"], model, reserve,
            )
    return Reservation(pool, attempt_id, price)
