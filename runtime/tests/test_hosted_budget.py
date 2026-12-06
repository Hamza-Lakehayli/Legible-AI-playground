import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from app.config import Settings
from app.hosted_budget import Reservation, reserve_attempt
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
        flags = await pool.fetchrow("SELECT accepting,billing_safe FROM runtime.admission_control")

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
            await pool.execute("UPDATE runtime.admission_control SET accepting=$1,billing_safe=$2", *flags.values())
            await pool.execute("DELETE FROM runtime.hosted_model_attempts WHERE workspace_id=$1", workspace)
            await pool.execute("DELETE FROM runtime.runs WHERE id=ANY($1::text[])", run_ids)
            await pool.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("usage", "expected"), [
    ({"prompt_tokens": 5000}, (5000, None, True, False, False, False)),
    ({"completion_tokens": 1200, "prompt_tokens": True}, (None, 1200, False, True, False, False)),
    ({"prompt_tokens": 1001, "completion_tokens": 1002}, (1001, 1002, True, True, False, False)),
    ({"prompt_tokens": 10**30, "completion_tokens": -1}, (2**63 - 1, None, True, False, True, False)),
])
def test_known_overage_pauses_and_retains_evidence(monkeypatch, usage, expected):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=3)
        workspace, owner, actor = uuid4(), uuid4(), uuid4()
        run = f"anomaly_fixture_{uuid4().hex}"
        settings = Settings(
            _env_file=None,
            hosted_model_rates={"primary": dict(input_microusd_per_million=10**6, output_microusd_per_million=10**6,
                                               max_billable_input_tokens=1000, max_billable_output_tokens=1000)},
            hosted_run_budget_microusd=2000, hosted_workspace_month_budget_microusd=10_000,
            hosted_global_month_budget_microusd=10**12,
        )
        flags = await pool.fetchrow("SELECT accepting,billing_safe FROM runtime.admission_control")
        try:
            await pool.execute(
                """INSERT INTO runtime.runs (id,workspace_id,user_id,demo,status,worker_id,lease_until)
                   VALUES ($1,$2,$3,'governed-agent','running',$4,clock_timestamp()+interval '5 minutes')""",
                run, workspace, actor, owner,
            )
            reservation = await reserve_attempt(pool, settings, run, owner, "primary", 700)
            await reservation.settle({"prompt_tokens": 1000})
            assert await pool.fetchval(
                "SELECT settled_microusd FROM runtime.hosted_model_attempts WHERE id=$1", reservation.attempt_id,
            ) is None
            original = Reservation._record_anomaly

            async def fail_after_write(self, *args):
                await original(self, *args)
                raise RuntimeError("fixture transaction failure")

            with monkeypatch.context() as patch:
                patch.setattr(Reservation, "_record_anomaly", fail_after_write)
                with pytest.raises(RuntimeError, match="fixture transaction failure"):
                    await reservation.settle(usage)
            assert await pool.fetchval(
                "SELECT count(*) FROM runtime.hosted_budget_anomalies WHERE attempt_id=$1", reservation.attempt_id,
            ) == 0
            assert await pool.fetchrow("SELECT accepting,billing_safe FROM runtime.admission_control") == flags
            if expected[0] is not None and expected[1] is not None:
                # A later correction must restore the effective full hold.
                await reservation.settle({"prompt_tokens": 50, "completion_tokens": 20})
            with pytest.raises(HostedBudgetError, match="reconciliation"):
                await reservation.settle(usage)
            # A fresh connection sees the same pause and evidence.
            conn = await asyncpg.connect(url)
            try:
                row = await conn.fetchrow(
                    """SELECT observed_input_tokens, observed_output_tokens, input_exceeded, output_exceeded,
                              input_overflow, output_overflow FROM runtime.hosted_budget_anomalies WHERE attempt_id=$1""",
                    reservation.attempt_id,
                )
                assert tuple(row) == expected
                assert tuple(await conn.fetchrow("SELECT accepting,billing_safe FROM runtime.admission_control")) == (False, False)
            finally:
                await conn.close()
            with pytest.raises(HostedBudgetError, match="reconciliation"):
                await reservation.settle({"prompt_tokens": 10, "completion_tokens": 20})
            assert await pool.fetchval(
                "SELECT count(*) FROM runtime.hosted_budget_anomalies WHERE attempt_id=$1", reservation.attempt_id,
            ) == 1
            await pool.execute("UPDATE runtime.admission_control SET billing_safe=true")
            with pytest.raises(HostedBudgetError, match="budget reached"):
                await reserve_attempt(pool, settings, run, owner, "primary", 700)
        finally:
            await pool.execute("UPDATE runtime.admission_control SET accepting=$1,billing_safe=$2", *flags.values())
            await pool.execute("DELETE FROM runtime.hosted_model_attempts WHERE workspace_id=$1", workspace)
            await pool.execute("DELETE FROM runtime.runs WHERE id=$1", run)
            await pool.close()

    asyncio.run(scenario())
