import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest

from app import runs
from app.main import app
from tests.test_runs import _async_value


def test_recovery_leaves_live_worker_and_fences_expired_workers(monkeypatch):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Run ownership tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=2, max_size=2)
        live_id, expired_id, legacy_id = (f"lease_{uuid4().hex}" for _ in range(3))
        owner, workspace, user = uuid4(), uuid4(), uuid4()
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        try:
            await pool.executemany(
                """INSERT INTO runtime.runs (id, workspace_id, user_id, demo, status, worker_id, lease_until)
                   VALUES ($1, $2, $3, 'governed-agent', 'running', $4,
                           clock_timestamp() + $5 * interval '1 second')""",
                [(live_id, workspace, user, owner, 45), (expired_id, workspace, user, owner, -1),
                 (legacy_id, workspace, user, None, None)],
            )
            with pytest.raises(runs.WorkerLeaseLost):
                await runs._emit(expired_id, "message.delta", {}, owner=owner)
            with pytest.raises(runs.WorkerLeaseLost):
                await runs._set_status(expired_id, "waiting", owner=owner)
            with pytest.raises(runs.WorkerLeaseLost):
                await runs.finish_run(expired_id, "completed", {}, owner=owner)
            with pytest.raises(runs.WorkerLeaseLost):
                await runs._emit(live_id, "message.delta", {}, owner=uuid4())
            await asyncio.gather(runs.recover_interrupted_runs(), runs.recover_interrupted_runs())
            await runs._emit(live_id, "message.delta", {}, owner=owner)
            await runs.finish_run(live_id, "completed", {}, owner=owner)
            await runs.finish_run(expired_id, "completed", {}, owner=owner)
            rows = await pool.fetch(
                """SELECT r.id, r.status, r.worker_id, r.lease_until, e.type
                   FROM runtime.runs r JOIN runtime.run_events e ON e.run_id = r.id
                   WHERE r.workspace_id = $1 AND e.type LIKE 'run.%'""", workspace,
            )
            assert len(rows) == 3
            assert {row["id"]: (row["status"], row["type"]) for row in rows} == {
                live_id: ("completed", "run.completed"),
                expired_id: ("failed", "run.failed"),
                legacy_id: ("failed", "run.failed"),
            }
            assert all(row["worker_id"] is None and row["lease_until"] is None for row in rows)
        finally:
            await pool.execute("DELETE FROM runtime.runs WHERE workspace_id = $1", workspace)
            await pool.close()

    asyncio.run(scenario())


def test_only_author_can_decide_an_open_model_wait(monkeypatch):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Model wait tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=2)
        owner, workspace, author, teammate, wait = (uuid4() for _ in range(5))
        run_id = f"wait_{uuid4().hex}"
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        monkeypatch.setattr(runs, "_claims_from_request", lambda request: {
            "ws": str(workspace), "sub": request.headers["fixture-user"],
        })
        try:
            await pool.execute(
                """INSERT INTO runtime.runs (id, workspace_id, user_id, demo, status, worker_id, lease_until)
                   VALUES ($1, $2, $3, 'governed-agent', 'running', $4, clock_timestamp() + interval '45 seconds')""",
                run_id, workspace, author, owner,
            )
            await runs._control_model_wait(run_id, owner, wait.hex, "prompt")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as client:
                path = f"/runs/{run_id}/model-waits/{wait}"
                assert (await client.post(f"{path}/cancel", headers={"fixture-user": str(teammate)})).status_code == 404
                headers = {"fixture-user": str(author)}
                for _ in range(2):
                    assert (await client.post(f"{path}/keep", headers=headers)).status_code == 200
                assert await runs._control_model_wait(run_id, owner, wait.hex, "expire") == "keep"
                assert (await client.post(f"{path}/cancel", headers=headers)).status_code == 200
                assert await runs._control_model_wait(run_id, owner, wait.hex, "close") == "cancel"
                assert (await client.post(f"{path}/keep", headers=headers)).status_code == 409
                assert await pool.fetchval(
                    "SELECT count(*) FROM runtime.run_events WHERE run_id = $1 AND type = 'model.wait_decision'", run_id,
                ) == 2
        finally:
            await pool.execute("DELETE FROM runtime.runs WHERE id = $1", run_id)
            await pool.close()

    asyncio.run(scenario())
