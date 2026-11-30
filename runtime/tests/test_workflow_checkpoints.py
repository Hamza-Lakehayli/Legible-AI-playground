import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from app.workflow_checkpoints import claim_resume, save_checkpoint


def test_checkpoint_migration_and_concurrent_claim():
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Checkpoint tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=2, max_size=2)
        run_id, approval_id = uuid4().hex, uuid4().hex
        workspace, author = uuid4(), uuid4()
        migration = Path(__file__).resolve().parents[1] / "migrations/002_workflow_resume.sql"
        try:
            await pool.execute(migration.read_text(encoding="utf-8"))
            await pool.execute(migration.read_text(encoding="utf-8"))
            await pool.execute(
                """INSERT INTO runtime.runs (id, workspace_id, user_id, demo, status)
                   VALUES ($1, $2, $3, 'governed-agent', 'waiting')""",
                run_id, workspace, author,
            )
            expiry = await pool.fetchval(
                """INSERT INTO runtime.approvals
                   (id, run_id, workspace_id, tool, arguments, risk, status, expires_at)
                   VALUES ($1, $2, $3, 'orders.refund', '{}', 'high', 'pending',
                           now() + interval '5 minutes') RETURNING expires_at""",
                approval_id, run_id, workspace,
            )
            state = {"input": "Check fixture order.", "graph": {"nodes": []}}
            async with pool.acquire() as connection:
                assert await save_checkpoint(connection, run_id, approval_id, expiry, state)
                assert not await save_checkpoint(connection, run_id, approval_id, expiry, state)
                assert await claim_resume(connection, run_id, approval_id) is None
                row = await connection.fetchrow(
                    "SELECT approval_id, snapshot FROM runtime.workflow_checkpoints WHERE run_id = $1",
                    run_id,
                )
                assert row["approval_id"] == approval_id
                assert json.loads(row["snapshot"]) == state
            await pool.execute(
                "UPDATE runtime.approvals SET status = 'approved' WHERE id = $1",
                approval_id,
            )

            async def claim():
                async with pool.acquire() as connection:
                    return await claim_resume(connection, run_id, approval_id)

            claims = [row for row in await asyncio.gather(claim(), claim()) if row is not None]
            assert len(claims) == 1
            assert claims[0]["decision"] == "approved"
            assert claims[0]["approval_id"] == approval_id
            statement = """INSERT INTO runtime.workflow_tool_executions
                           (run_id, execution_key, result) VALUES ($1, $2, '{}')"""
            await pool.execute(statement, run_id, "fixture-action")
            with pytest.raises(asyncpg.UniqueViolationError):
                await pool.execute(statement, run_id, "fixture-action")
        finally:
            await pool.execute("DELETE FROM runtime.runs WHERE id = $1", run_id)
            await pool.close()

    asyncio.run(scenario())
