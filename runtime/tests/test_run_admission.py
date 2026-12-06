import asyncio
import os
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest

from app import runs
from app.main import app
from tests.test_runs import _async_value


@pytest.mark.parametrize("case", [
    "quota", "capacity", "rollback", "request-id", "workspace", "pilot-shared", "pilot-split",
])
def test_run_admission_transactions(monkeypatch, case):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Admission tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=2, max_size=8)
        workspaces = [uuid4() for _ in range(6)]
        user = uuid4()
        pilot = case in {"pilot-shared", "pilot-split"}
        cap = 3 if pilot else 2 if case == "capacity" else 8
        limit = 2 if case == "quota" else 60
        dispatched = []

        async def worker(run_id, task_input, *, owner):
            dispatched.append(run_id)

        def claims(request, expected_demo=None):
            return {
                "ws": request.headers["fixture-workspace"], "sub": request.headers.get("fixture-user", str(user)),
                "demo": "governed-agent", "limits": {"runs_per_day": limit},
            }

        monkeypatch.setattr(runs, "_claims_from_request", claims)
        monkeypatch.setattr(runs, "_run_worker", worker)
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        monkeypatch.setattr(runs, "get_settings", lambda: SimpleNamespace(
            nvidia_model="fixture", max_active_runs=cap, max_active_runs_per_workspace=3 if pilot else 2,
        ))
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://runtime",
            ) as client:
                async def start(workspace, *, actor=user, **fields):
                    return await client.post("/runs", json={"input": "fixture", **fields},
                                             headers={"fixture-workspace": str(workspace), "fixture-user": str(actor)})

                async def counts():
                    return (
                        await pool.fetchval("SELECT count(*) FROM runtime.runs WHERE workspace_id = ANY($1::uuid[])", workspaces),
                        await pool.fetchval("SELECT coalesce(sum(runs), 0) FROM runtime.usage_daily WHERE workspace_id = ANY($1::uuid[])", workspaces),
                    )

                if case == "rollback":
                    async def fail(*args):
                        raise RuntimeError("fixture event insert failure")

                    monkeypatch.setattr(runs, "_insert_event", fail)
                    assert (await start(workspaces[0], request_id=str(uuid4()))).status_code == 500
                    assert await counts() == (0, 0)
                    assert not dispatched
                    return

                if case == "request-id":
                    request_id = str(uuid4())
                    workspace = workspaces[0]
                    first, second = await asyncio.gather(*(start(workspace, request_id=request_id) for _ in range(2)))
                    assert first.status_code == second.status_code == 201
                    assert first.json() == second.json()
                    assert await counts() == (1, 1)
                    assert dispatched == [first.json()["run_id"]]
                    path = f"/run-requests/{request_id}"
                    headers = {"fixture-workspace": str(workspace)}
                    for _ in range(2):
                        found = await client.get(path, headers=headers)
                        assert found.status_code == 200 and found.json() == first.json()
                        assert found.headers["Cache-Control"] == "private, no-store"
                    denied = await client.get(path, headers={**headers, "fixture-user": str(uuid4())})
                    assert denied.status_code == 404
                    assert (await client.get(path, headers={"fixture-workspace": str(workspaces[1])})).status_code == 404
                    assert await counts() == (1, 1)
                    assert await pool.fetchval(
                        "SELECT count(*) FROM runtime.run_events WHERE run_id = $1", first.json()["run_id"]
                    ) == 1
                    conflict = await start(workspace, request_id=request_id, input="another request")
                    assert conflict.status_code == 409 and await counts() == (1, 1)
                    other = await start(workspace, request_id=request_id, actor=uuid4())
                    assert other.status_code == 201 and other.json()["run_id"] != first.json()["run_id"]
                    assert await counts() == (2, 2)
                    return

                if pilot:
                    targets = [workspaces[0]] * 4 if case == "pilot-shared" else workspaces[:4]
                    accepted = await asyncio.gather(*(
                        start(ws, request_id=str(uuid4())) for ws in targets[:2]
                    ))
                    assert [response.status_code for response in accepted] == [201, 201]
                    waiting = accepted[0].json()["run_id"]
                    await pool.execute("UPDATE runtime.runs SET status = 'waiting' WHERE id = $1", waiting)
                    request_id = str(uuid4())
                    third = await start(targets[2], request_id=request_id)
                    assert third.status_code == 201
                    overflow_id = str(uuid4())
                    overflow = await start(targets[3], request_id=overflow_id)
                    assert overflow.status_code == 503 and overflow.headers["Retry-After"] == "5"
                    assert overflow.json()["detail"]["code"] == "run_capacity"
                    repeated = await start(targets[2], request_id=request_id)
                    assert repeated.status_code == 201 and repeated.json() == third.json()
                    assert await counts() == (3, 3)
                    assert len(set(dispatched)) == len(dispatched) == 3
                    await pool.execute("UPDATE runtime.runs SET status = 'completed' WHERE id = $1", waiting)
                    assert (await start(targets[3], request_id=overflow_id)).status_code == 201
                    assert await counts() == (4, 4)
                    return

                if case == "workspace":
                    ws = workspaces[0]
                    responses = await asyncio.gather(*(start(ws, request_id=str(uuid4())) for _ in range(4)))
                    admitted = [r.json()["run_id"] for r in responses if r.status_code == 201]
                    assert sorted(r.status_code for r in responses) == [201, 201, 503, 503]
                    await pool.execute("UPDATE runtime.runs SET status = 'waiting' WHERE id = ANY($1::text[])", admitted)
                    assert (await start(ws)).status_code == 503
                    assert (await start(workspaces[1])).status_code == 201
                    await pool.execute("UPDATE runtime.runs SET status = 'completed' WHERE id = $1", admitted[0])
                    assert (await start(ws)).status_code == 201
                    assert await counts() == (4, 4)
                    return
                requests = [workspaces[0]] * 6 if case == "quota" else workspaces
                responses = await asyncio.gather(*(start(ws) for ws in requests))
                accepted = [response for response in responses if response.status_code == 201]
                rejected = [response for response in responses if response.status_code != 201]
                assert len(accepted) == 2
                assert await counts() == (2, 2)
                if case == "quota":
                    assert all(r.status_code == 429 and int(r.headers["Retry-After"]) > 0 for r in rejected)
                else:
                    assert all(r.status_code == 503 and r.json()["detail"]["code"] == "run_capacity" for r in rejected)
                    await pool.execute("UPDATE runtime.runs SET status = 'completed' WHERE id = $1", accepted[0].json()["run_id"])
                    assert (await start(workspaces[0])).status_code == 201
                    assert await counts() == (3, 3)
        finally:
            await pool.execute("DELETE FROM runtime.runs WHERE workspace_id = ANY($1::uuid[])", workspaces)
            await pool.execute("DELETE FROM runtime.usage_daily WHERE workspace_id = ANY($1::uuid[])", workspaces)
            await pool.close()

    asyncio.run(scenario())
