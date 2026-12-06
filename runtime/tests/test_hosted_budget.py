import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from app.config import Settings
from app.hosted_budget import reserve_attempt
from app.model_requests import HostedBudgetError


def test_paid_attempts_reserve_atomically_and_unknown_usage_stays_held():
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=4)
        workspace, owner, actor = uuid4(), uuid4(), uuid4()
        run_ids = [f"budget_fixture_{uuid4().hex}" for _ in range(3)]
        prices = dict(input_microusd_per_million=10**6, output_microusd_per_million=10**6,
                      max_billable_input_tokens=1000, max_billable_output_tokens=1000)
        settings = Settings(_env_file=None, hosted_model_rates={"primary": prices, "fallback": prices},
                            hosted_run_budget_microusd=6000, hosted_workspace_month_budget_microusd=2000,
                            hosted_global_month_budget_microusd=10**12)

        async def reserve(run, model="primary"):
            return await reserve_attempt(pool, settings, run, owner, model, 700)

        try:
            for run in run_ids:
                await pool.execute(
                    """INSERT INTO runtime.runs (id,workspace_id,user_id,demo,status,worker_id,lease_until)
                       VALUES ($1,$2,$3,'governed-agent','running',$4,clock_timestamp()+interval '5 minutes')""",
                    run, workspace, actor, owner,
                )
            with pytest.raises(HostedBudgetError, match="not configured"):
                await reserve(run_ids[0], "unknown")
            results = await asyncio.gather(*(reserve(run) for run in run_ids), return_exceptions=True)
            successful = [index for index, result in enumerate(results) if not isinstance(result, Exception)]
            assert len(successful) == 1 and sum(isinstance(r, HostedBudgetError) for r in results) == 2
            index, = successful
            first = results[index]
            await first.settle(None)
            with pytest.raises(HostedBudgetError, match="budget reached"):
                await reserve(run_ids[index], "fallback")
            await first.settle({"prompt_tokens": 0, "completion_tokens": 0})
            await first.settle({"prompt_tokens": 50, "completion_tokens": 20})
            assert await pool.fetchval(
                "SELECT settled_microusd FROM runtime.hosted_model_attempts WHERE id=$1", first.attempt_id,
            ) == 0
            fallback = await reserve(run_ids[index], "fallback")
            assert fallback.attempt_id != first.attempt_id
            await pool.execute(
                "UPDATE runtime.hosted_model_attempts SET month=month-interval '1 month' WHERE id=$1",
                fallback.attempt_id,
            )
            await reserve(run_ids[(index + 1) % 3])
            with pytest.raises(HostedBudgetError, match="reconciliation"):
                await fallback.settle({"prompt_tokens": 1001, "completion_tokens": 1})
            with pytest.raises(HostedBudgetError, match="reconciliation"):
                await reserve(run_ids[index])
        finally:
            await pool.execute("UPDATE runtime.admission_control SET accepting=true,billing_safe=true")
            await pool.execute("DELETE FROM runtime.hosted_model_attempts WHERE workspace_id=$1", workspace)
            await pool.execute("DELETE FROM runtime.runs WHERE id=ANY($1::text[])", run_ids)
            await pool.close()

    asyncio.run(scenario())
