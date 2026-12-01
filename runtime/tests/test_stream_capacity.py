import asyncio
import os
from contextlib import nullcontext
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest
from fastapi import HTTPException
from starlette.requests import ClientDisconnect

from app import runs
from tests.test_runs import _async_value


def test_stream_leases_bound_concurrent_connections_and_release(monkeypatch):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Expected the disposable legible_test database")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=2, max_size=4)
        workspaces = [uuid4() for _ in range(3)]
        user = uuid4()
        ids = [f"stream_{uuid4().hex}" for _ in workspaces]
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        monkeypatch.setattr(runs, "_STREAM_CAPACITY", 2)
        monkeypatch.setattr(runs, "_STREAM_WORKSPACE_CAPACITY", 1)
        monkeypatch.setattr(runs, "_claims_from_request", lambda req: {"ws": req.workspace, "sub": str(user)})

        async def connect(i):
            return await runs.run_events(ids[i], SimpleNamespace(
                workspace=str(workspaces[i]), headers={}, is_disconnected=lambda: _async_value(False),
            ))

        async def consume(response, disconnect=False):
            messages = []

            async def send(message):
                messages.append(message)
                if disconnect and message["type"] == "http.response.body":
                    raise OSError("fixture disconnect")

            with pytest.raises(ClientDisconnect) if disconnect else nullcontext():
                await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send)
            return b"".join(message.get("body", b"") for message in messages)

        try:
            await pool.executemany(
                """INSERT INTO runtime.runs (id, workspace_id, user_id, demo, status)
                   VALUES ($1, $2, $3, 'governed-agent', 'completed')""",
                [(rid, ws, user) for rid, ws in zip(ids, workspaces)],
            )
            await runs._emit(ids[0], "run.completed", {"output": "fixture"})
            results = await asyncio.gather(connect(0), connect(0), return_exceptions=True)
            blocked, = [r for r in results if isinstance(r, HTTPException)]
            first, = [r for r in results if not isinstance(r, Exception)]
            assert blocked.status_code == 503 and blocked.headers["Retry-After"] == "5"
            old = await connect(1)
            with pytest.raises(HTTPException, match="503"):
                await connect(2)
            assert b"run.completed" in await consume(first)
            new = await connect(2)
            await consume(new, disconnect=True)
            assert not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM runtime.event_stream_leases WHERE id=$1)", new.lease_id)
            await pool.execute("UPDATE runtime.event_stream_leases SET expires_at=clock_timestamp() WHERE id=$1", old.lease_id)
            assert not await runs._renew_stream(pool, old.lease_id)
            await consume(await connect(1))
            assert not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM runtime.event_stream_leases WHERE id=$1)", old.lease_id)
        finally:
            await pool.execute("DELETE FROM runtime.event_stream_leases WHERE workspace_id=ANY($1::uuid[])", workspaces)
            await pool.execute("DELETE FROM runtime.runs WHERE id=ANY($1::text[])", ids)
            await pool.close()

    asyncio.run(scenario())
