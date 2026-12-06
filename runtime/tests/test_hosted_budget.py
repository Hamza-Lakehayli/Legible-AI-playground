import asyncio
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest

from app.config import Settings
from app.hosted_budget import Reservation, reserve_attempt
from app.model_requests import HostedBudgetError, request_completion, reserve_hosted_attempt
from tests.test_model_requests import setup_client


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


@pytest.mark.parametrize("binding_cap", ["run", "workspace", "global"])
def test_independent_cap_rejects_before_provider_and_ledger_write(monkeypatch, binding_cap):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=5)
        owner, actor = uuid4(), uuid4()
        run_ids = [f"individual_cap_{uuid4().hex}" for _ in range(3)]
        workspace_ids = [uuid4(), uuid4(), uuid4()]
        if binding_cap == "workspace":
            workspace_ids = [workspace_ids[0]] * 3
        prices = dict(input_microusd_per_million=10**6, output_microusd_per_million=10**6,
                      max_billable_input_tokens=1000, max_billable_output_tokens=1000)
        baseline = await pool.fetchval(
            """SELECT coalesce(sum(CASE WHEN a.attempt_id IS NULL THEN
                       coalesce(m.settled_microusd,m.reserved_microusd) ELSE m.reserved_microusd END),0)
               FROM runtime.hosted_model_attempts m
               LEFT JOIN runtime.hosted_budget_anomalies a ON a.attempt_id=m.id
               WHERE m.month=date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC')::date""",
        )
        settings = Settings(
            _env_file=None, hosted_model_rates={"primary": prices, "fallback": prices},
            hosted_run_budget_microusd=2000 if binding_cap == "run" else 10_000,
            hosted_workspace_month_budget_microusd=2000 if binding_cap == "workspace" else 10_000,
            hosted_global_month_budget_microusd=baseline + (2000 if binding_cap == "global" else 100_000),
        )
        calls = []

        async def provider(request):
            calls.append(json.loads(request.content)["model"])
            if binding_cap == "run":
                return httpx.Response(503)
            return httpx.Response(200, json={"choices": [{"message": {"content": "Fixture"}}]})

        setup_client(monkeypatch, provider, fallback_model="fallback")

        async def complete(run):
            async def reserve(model, max_tokens):
                return await reserve_attempt(pool, settings, run, owner, model, max_tokens)

            token = reserve_hosted_attempt.set(reserve)
            try:
                return await request_completion({"model": "primary", "messages": [], "max_tokens": 700})
            finally:
                reserve_hosted_attempt.reset(token)

        try:
            for run, workspace in zip(run_ids, workspace_ids):
                await pool.execute(
                    """INSERT INTO runtime.runs (id,workspace_id,user_id,demo,status,worker_id,lease_until)
                       VALUES ($1,$2,$3,'governed-agent','running',$4,clock_timestamp()+interval '5 minutes')""",
                    run, workspace, actor, owner,
                )
            contenders = [run_ids[0]] if binding_cap == "run" else run_ids
            results = await asyncio.gather(*(complete(run) for run in contenders), return_exceptions=True)
            failures = [result for result in results if isinstance(result, HostedBudgetError)]
            assert len(failures) == (1 if binding_cap == "run" else 2)
            assert all("budget reached" in str(result) for result in failures)
            assert calls == ["primary"]
            rows = await pool.fetch(
                """SELECT model, reserved_microusd, settled_microusd FROM runtime.hosted_model_attempts
                   WHERE run_id=ANY($1::text[])""", run_ids,
            )
            assert [tuple(row) for row in rows] == [("primary", 2000, None)]
            # The next attempt would be 1 microdollar beyond the chosen cap.
            near_cap = settings.model_copy(update={
                "hosted_run_budget_microusd": 3999 if binding_cap == "run" else 10_000,
                "hosted_workspace_month_budget_microusd": 3999 if binding_cap == "workspace" else 10_000,
                "hosted_global_month_budget_microusd": baseline + (3999 if binding_cap == "global" else 100_000),
            })
            run = run_ids[0] if binding_cap == "run" else run_ids[1]
            with pytest.raises(HostedBudgetError, match="budget reached"):
                await reserve_attempt(pool, near_cap, run, owner, "fallback", 700)
            assert await pool.fetchval("SELECT count(*) FROM runtime.hosted_model_attempts WHERE run_id=ANY($1::text[])",
                                       run_ids) == 1
        finally:
            await pool.execute("DELETE FROM runtime.hosted_model_attempts WHERE run_id=ANY($1::text[])", run_ids)
            await pool.execute("DELETE FROM runtime.runs WHERE id=ANY($1::text[])", run_ids)
            await pool.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("usage", "expected"), [
    ({"prompt_tokens": 5000}, (5000, 0, True, False, False, False)),
    ({"completion_tokens": 1200, "prompt_tokens": True}, (1000, 1200, False, True, False, False)),
    ({"prompt_tokens": 1001, "completion_tokens": 1002}, (1001, 1002, True, True, False, False)),
    ({"prompt_tokens": 10**30, "completion_tokens": -1}, (2**63 - 1, 0, True, False, True, False)),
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
            await reservation.settle({"completion_tokens": 0})
            assert tuple(await pool.fetchrow(
                "SELECT input_tokens,output_tokens,settled_microusd FROM runtime.hosted_model_attempts WHERE id=$1",
                reservation.attempt_id,
            )) == (1000, 0, None)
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
            if expected[2] and expected[3]:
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
