import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from app import builder, runs
from app.workflow_checkpoints import claim_resume, save_checkpoint
from tests.test_builder import _edge, _graph, _node
from tests.test_runs import _async_value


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


def test_durable_pause_and_resume_transactions(monkeypatch):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Checkpoint tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=2, max_size=4)
        run_id, worker, workspace, author, approver = uuid4().hex, uuid4(), uuid4(), uuid4(), uuid4()
        original = {"order_id": "4821", "amount": "1.00"}
        snapshot = builder.WorkflowContinuation(
            graph=_graph([_node("start", "start"), _node("refund", "tool", tool="orders.refund", arguments=original),
                          _node("end", "end")], [_edge("start", "refund"), _edge("refund", "end")]),
            agents={}, input="fixture", last="fixture", node_id="refund", steps=2, tokens_in=0,
            tokens_out=0, elapsed=0, prepared=builder.PreparedTool(
                tool="orders.refund", arguments=original, node={"id": "refund", "label": "refund"},
                risk="high", execution_key="2:0",
            ),
        )
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        try:
            await pool.execute(
                """INSERT INTO runtime.runs (id, workspace_id, user_id, demo, status, worker_id, lease_until)
                   VALUES ($1, $2, $3, 'governed-agent', 'running', $4, clock_timestamp() + interval '60 seconds')""",
                run_id, workspace, author, worker,
            )

            async def refuse_checkpoint(*args):
                return False

            with monkeypatch.context() as patch:
                patch.setattr(runs, "save_checkpoint", refuse_checkpoint)
                with pytest.raises(RuntimeError, match="save workflow"):
                    await runs._pause_workflow(run_id, snapshot, owner=worker)
            assert await pool.fetchval("SELECT status FROM runtime.runs WHERE id = $1", run_id) == "running"
            assert not await pool.fetchval("SELECT count(*) FROM runtime.approvals WHERE run_id = $1", run_id)
            assert not await pool.fetchval("SELECT count(*) FROM runtime.run_events WHERE run_id = $1", run_id)

            await runs._pause_workflow(run_id, snapshot, owner=worker)
            assert await pool.fetchval("SELECT status FROM runtime.runs WHERE id = $1", run_id) == "waiting"
            assert await runs._claim_workflow_resume(run_id) is None
            await pool.execute(
                """UPDATE runtime.approvals SET status = 'edited', arguments = $2::jsonb, decided_by = $3
                   WHERE run_id = $1""", run_id, '{"order_id":"4821","amount":"49.9"}', approver,
            )
            with pytest.raises(runs.InvalidWorkflowCheckpoint, match="arguments"):
                await runs._claim_workflow_resume(run_id)
            assert not await pool.fetchval("SELECT claimed_at FROM runtime.workflow_checkpoints WHERE run_id = $1", run_id)
            await pool.execute("UPDATE runtime.approvals SET arguments = $2::jsonb WHERE run_id = $1",
                               run_id, '{"order_id":"4821","amount":"49.90"}')

            insert_event = runs._insert_event

            async def fail_before_commit(conn, rid, event_type, payload):
                await insert_event(conn, rid, event_type, payload)
                if event_type == "tool.completed":
                    raise RuntimeError("fixture pre-commit failure")

            with monkeypatch.context() as patch:
                patch.setattr(runs, "_insert_event", fail_before_commit)
                with pytest.raises(RuntimeError, match="fixture pre-commit"):
                    await runs._claim_workflow_resume(run_id)
            assert not await pool.fetchval("SELECT count(*) FROM runtime.workflow_tool_executions WHERE run_id = $1", run_id)
            assert not await pool.fetchval("SELECT claimed_at FROM runtime.workflow_checkpoints WHERE run_id = $1", run_id)

            results = await asyncio.gather(runs._claim_workflow_resume(run_id), runs._claim_workflow_resume(run_id))
            [(new_owner, restored, result)] = [claim for claim in results if claim is not None]
            assert new_owner != worker and restored == snapshot and result["success"]
            assert await runs._claim_workflow_resume(run_id) is None
            stored = await pool.fetchval("SELECT result FROM runtime.workflow_tool_executions WHERE run_id = $1", run_id)
            assert json.loads(stored) == result
            rows = await pool.fetch("SELECT type, payload FROM runtime.run_events WHERE run_id = $1 ORDER BY seq", run_id)
            assert [row["type"] for row in rows] == ["approval.required", "approval.resolved", "tool.completed"]
            resolution = json.loads(rows[1]["payload"])
            assert resolution["decided_by"] == str(approver)
            assert resolution["arguments"]["amount"] == "49.90"
        finally:
            await pool.execute("DELETE FROM runtime.runs WHERE id = $1", run_id)
            await pool.close()

    asyncio.run(scenario())
