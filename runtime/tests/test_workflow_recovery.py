"""Database-backed recovery tests; point the opt-in URL at disposable Postgres."""

import asyncio
import os
from uuid import uuid4
from urllib.parse import urlsplit

import asyncpg
import pytest

from app import runs


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Durable approval resume is not yet implemented")
@pytest.mark.parametrize("request_kind", ["direct tool", "agent tool"])
def test_restart_preserves_original_approval(monkeypatch, request_kind):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Recovery tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=2)
        run_id = f"restart_test_{uuid4().hex}"
        approval_id = f"approval_{uuid4().hex}"
        workspace, user = uuid4(), uuid4()

        async def get_pool():
            return pool

        monkeypatch.setattr(runs, "get_pool", get_pool)
        try:
            async with pool.acquire() as connection:
                await connection.execute(
                    """INSERT INTO runtime.runs (id, workspace_id, user_id, demo, status)
                       VALUES ($1, $2, $3, 'governed-agent', 'waiting')""",
                    run_id, workspace, user,
                )
                await connection.execute(
                    """INSERT INTO runtime.approvals
                       (id, run_id, workspace_id, tool, arguments, risk, status, expires_at)
                       VALUES ($1, $2, $3, 'orders.refund', '{}', 'high', 'pending',
                               now() + interval '5 minutes')""",
                    approval_id, run_id, workspace,
                )
            await runs._emit(run_id, "approval.required", {
                "approval_id": approval_id,
                "tool": "orders.refund",
                "node": {"id": request_kind},
            })
            await runs.recover_interrupted_runs()
            assert await pool.fetchval(
                "SELECT status FROM runtime.runs WHERE id = $1", run_id,
            ) == "waiting"
            assert await pool.fetchval(
                "SELECT status FROM runtime.approvals WHERE id = $1", approval_id,
            ) == "pending"
        finally:
            await pool.execute("DELETE FROM runtime.runs WHERE id = $1", run_id)
            await pool.close()

    asyncio.run(scenario())
