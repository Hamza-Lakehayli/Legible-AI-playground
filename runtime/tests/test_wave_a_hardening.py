import asyncio
import hashlib
import json
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import main, model_requests, provider_connections, provider_routing, runs
from app.config import Settings
from app.hosted_budget import BUDGET_LOCK
from app.provider_cooldowns import record_cooldown
from app.providers import Route
from scripts import rewrap_provider_keys as rewrap
from tests.test_provider_execution import CANARY, fixture_route
from tests.test_runs import _async_value, _auth, _b64, _token


def database_url(name="legible_test"):
    variable = "LEGIBLE_TEST_DATABASE_URL" if name == "legible_test" else "LEGIBLE_REWRAP_TEST_DATABASE_URL"
    url = os.environ.get(variable)
    if not url:
        pytest.skip(f"{variable} is required for the disposable database test")
    parsed = urlsplit(url)
    assert parsed.hostname in ("127.0.0.1", "localhost") and parsed.path == "/" + name
    return url


@asynccontextmanager
async def admission_fixture(monkeypatch, *, rewrap_db=False):
    name = "legible_rewrap" if rewrap_db else "legible_test"
    async with asyncpg.create_pool(database_url(name), min_size=1, max_size=4) as pool:
        workspace, actor = uuid4(), uuid4()
        signer = Ed25519PrivateKey.generate()
        settings = Settings(
            runtime_token_public_key=_b64(signer.public_key().public_bytes_raw()),
            byok_enabled=True, byok_keyring={"v1": "ab" * 32, "v2": "cd" * 32},
            hosted_provider_keys={"openai": CANARY, "groq": CANARY},
            provider_routes=[fixture_route("openai", "fixture", quota_scope=workspace.hex, priority=1),
                             fixture_route("openai", "override", quota_scope=workspace.hex, priority=2),
                             fixture_route("groq", "other", quota_scope=workspace.hex, priority=3),
                             fixture_route("openrouter", "gateway", upstream="openai", serving_name="OpenAI")],
        )
        for module in (runs, provider_connections, provider_routing, model_requests):
            monkeypatch.setattr(module, "get_settings", lambda: settings)
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        scheduled = []
        monkeypatch.setattr(runs, "_schedule_worker", lambda *args: scheduled.append(args))

        def signed(purpose="run", **claims):
            now = int(time.time())
            return _auth(_token(signer, str(workspace), sub=str(actor), iat=now, exp=now+30,
                                purpose=purpose, aud="legible-runtime", funding_modes=["hosted_free", "byok"], **claims))

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://runtime") as client:
            try:
                yield pool, client, signed, settings, workspace, actor, scheduled
            finally:
                await pool.execute("""DELETE FROM runtime.provider_quota_reservations WHERE attempt_id IN
                    (SELECT id FROM runtime.hosted_model_attempts WHERE workspace_id=$1)""", workspace)
                await pool.execute("DELETE FROM runtime.hosted_model_attempts WHERE workspace_id=$1", workspace)
                await pool.execute("DELETE FROM runtime.runs WHERE workspace_id=$1", workspace)
                await pool.execute("DELETE FROM runtime.usage_daily WHERE workspace_id=$1", workspace)
                await pool.execute("DELETE FROM runtime.byok_usage_daily WHERE workspace_id=$1", workspace)
                await pool.execute("DELETE FROM runtime.provider_connection_events WHERE workspace_id=$1", workspace)
                await pool.execute("DELETE FROM runtime.provider_cooldowns WHERE scope=$1", workspace.hex)
                await pool.execute("DELETE FROM runtime.provider_connections WHERE workspace_id=$1", workspace)


async def save(client, signed, provider="openai"):
    response = await client.post("/provider-connections", headers=signed("providers:save", provider=provider),
                                 json={"api_key": CANARY})
    assert response.status_code == 200
    return response.json()


def byok_body(connection, **selection):
    return {"input": "Fixture", "funding_mode": "byok", "request_id": str(uuid4()), "model_selection": {
        "provider_id": "openai", "model_id": "fixture", "connection_id": connection["id"], **selection,
    }}


def test_fresh_generation_requires_confirmation_but_legacy_digest_replays(monkeypatch):
    async def scenario():
        async with admission_fixture(monkeypatch) as (pool, client, signed, _, ws, actor, scheduled):
            old = await save(client, signed)
            body = byok_body(old)
            old_payload = {"input": body["input"], "funding_mode": "byok", "kind": "agent", "spec": None,
                           "graph": None, "agents": {}, "model_selection": body["model_selection"]}
            digest = hashlib.sha256(json.dumps(old_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            await pool.execute("""INSERT INTO runtime.runs(id,workspace_id,user_id,demo,status,request_id,request_digest)
                                  VALUES($1,$2,$3,'governed-agent','completed',$4,$5)""",
                               "legacy-"+ws.hex, ws, actor, body["request_id"], digest)
            current = await save(client, signed)
            assert current["generation"] == old["generation"] + 1
            replay = await client.post("/runs", headers=signed(), json=body)
            assert replay.json() == {"run_id": "legacy-"+ws.hex, "status": "completed"}
            conflict = await client.post("/runs", headers=signed(), json={**body, "input": "Other input"})
            assert conflict.status_code == 409
            for selection in ({}, {"connection_generation": None}, {"connection_generation": old["generation"]}):
                response = await client.post("/runs", headers=signed(), json=byok_body(old, **selection))
                assert response.status_code == 422, response.text
            assert not scheduled
            assert await pool.fetchval("SELECT sum(runs) FROM runtime.byok_usage_daily WHERE workspace_id=$1", ws) is None
            catalogue = (await client.get("/provider-catalog")).json()["routes"]
            receipt = next(r.get("consent_revision") for r in catalogue
                           if r["funding_mode"] == "byok" and r["model_id"] == "fixture")
            choice = {"consent_revisions": {"openai:fixture": receipt}} if receipt else {}
            accepted = await client.post("/runs", headers=signed(), json=byok_body(
                current, connection_generation=current["generation"], **choice,
            ))
            assert accepted.status_code == 201 and len(scheduled) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("change", [{"revision": "next"}, {"upstream": "other"}, {"disclosure": "New terms"}])
def test_catalogue_receipt_changes_for_recipient_details(change):
    route = Route.model_validate(fixture_route("openrouter", "fixture", upstream="first", serving_name="First"))
    public = route.public("byok")
    assert public.get("consent_revision") and public["consent_revision"] == route.public("byok")["consent_revision"]
    assert route.model_copy(update=change).public("byok")["consent_revision"] != public["consent_revision"]
    assert "quota_scope" not in public and "consent_revision" not in route.public("hosted_free")


def test_consent_revision_mismatch_does_not_debit_or_dispatch(monkeypatch):
    async def scenario():
        async with admission_fixture(monkeypatch) as (pool, client, signed, settings, ws, _, scheduled):
            connection = await save(client, signed)
            route = Route.model_validate(settings.provider_routes[0])
            receipt = route.public("byok").get("consent_revision", "v1:"+"a"*64)
            settings.provider_routes[0]["disclosure"] = "New synthetic disclosure"
            response = await client.post("/runs", headers=signed(), json=byok_body(
                connection, connection_generation=connection["generation"], consent_revisions={route.key: receipt},
            ))
            assert response.status_code == 422 and "confirm" in response.text.lower(), response.text
            assert not scheduled
            assert await pool.fetchval("SELECT sum(runs) FROM runtime.byok_usage_daily WHERE workspace_id=$1", ws) is None

    asyncio.run(scenario())


def test_infinite_retry_survives_roundtrip_and_returns_429(monkeypatch):
    async def scenario():
        async with admission_fixture(monkeypatch) as (pool, client, signed, _, ws, _, scheduled):
            key = ("hosted_free", "openai", ws.hex)
            await record_cooldown(pool, key, "9"*40)
            await record_cooldown(pool, key, "60")
            async with asyncpg.create_pool(database_url(), min_size=1, max_size=2) as restarted:
                monkeypatch.setattr(runs, "get_pool", lambda: _async_value(restarted))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, raise_app_exceptions=False),
                                             base_url="http://runtime") as restarted_client:
                    response = await restarted_client.post("/runs", headers=signed(), json={
                        "input": "Fixture", "funding_mode": "hosted_free",
                        "model_selection": {"provider_id": "openai", "model_id": "fixture"},
                    })
            assert response.status_code == 429 and "retry-after" not in response.headers
            assert response.json()["detail"]["code"] == "provider_rate_limited"
            assert "retry_at" not in response.json()["detail"] and not scheduled
            assert await pool.fetchval("SELECT sum(runs) FROM runtime.usage_daily WHERE workspace_id=$1", ws) is None

    asyncio.run(scenario())


def test_queued_cooldown_stops_hold_and_send(monkeypatch):
    async def scenario():
        async with admission_fixture(monkeypatch) as (pool, _, _, settings, ws, actor, _):
            run_id, worker = "queued-"+ws.hex, uuid4()
            await pool.execute("""INSERT INTO runtime.runs(id,workspace_id,user_id,demo,status,worker_id,lease_until)
                                  VALUES($1,$2,$3,'governed-agent','running',$4,clock_timestamp()+interval '5 minutes')""",
                               run_id, ws, actor, worker)
            route = Route.model_validate(settings.provider_routes[0])
            binding = provider_routing.RunInference(mode="hosted_free", routes=[provider_routing.PinnedRoute.from_route(route)])
            calls = []

            async def upstream(request):
                calls.append(request.method)
                return httpx.Response(200, json={"model": route.model_id, "choices": [{"message": {"content": "Fixture"}}]})

            cls = httpx.AsyncClient
            monkeypatch.setattr(model_requests.httpx, "AsyncClient",
                                lambda **kwargs: cls(transport=httpx.MockTransport(upstream), **kwargs))
            async with pool.acquire() as locker:
                pid = locker.get_server_pid()
                token = model_requests.inference_targets.set(provider_routing.dispatch_targets(pool, run_id, worker, binding))
                try:
                    async with locker.transaction():
                        await locker.execute("SELECT pg_advisory_xact_lock($1::bigint)", BUDGET_LOCK)
                        task = asyncio.create_task(model_requests._request_with_budget({"model": route.model_id, "messages": []}))
                        async with asyncio.timeout(5):
                            while not await locker.fetchval("""SELECT EXISTS(SELECT 1 FROM pg_locks
                                  WHERE NOT granted AND locktype='advisory' AND $1=ANY(pg_blocking_pids(pid)))""", pid):
                                await asyncio.sleep(.01)
                        await record_cooldown(pool, ("hosted_free", route.provider_id, ws.hex), "60")
                    with pytest.raises(model_requests.ProviderRateLimited):
                        await asyncio.wait_for(task, 5)
                finally:
                    model_requests.inference_targets.reset(token)
            assert calls == []
            assert await pool.fetchval("SELECT count(*) FROM runtime.hosted_model_attempts WHERE run_id=$1", run_id) == 0

    asyncio.run(scenario())


def test_rewrap_busy_does_not_block_an_unrelated_disconnect(monkeypatch, capsys):
    async def scenario():
        async with admission_fixture(monkeypatch, rewrap_db=True) as (pool, client, signed, settings, ws, _, _):
            assert not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM runtime.provider_connections)")
            first = await save(client, signed)
            await save(client, signed, "groq")
            settings.byok_key_version = "v2"
            other = await save(client, signed, "openrouter")
            async with pool.acquire() as handoff, pool.acquire() as rotation:
                async with handoff.transaction():
                    await handoff.fetchrow("SELECT id FROM runtime.provider_connections WHERE id=$1 FOR SHARE", UUID(first["id"]))
                    assert await asyncio.wait_for(rewrap.run_rewrap(rotation, settings), 3) == 2
                    incomplete = capsys.readouterr()
                    assert not incomplete.out and "1 still need rotation" in incomplete.err and CANARY not in incomplete.err
                    response = await client.delete(f"/provider-connections/{other['id']}",
                                                   headers=signed("providers:revoke", connection=other["id"]))
                    assert response.status_code == 200
                async with pool.acquire() as other_worker:
                    counts = await asyncio.gather(*(rewrap.rewrap_batch(conn, settings)
                                                    for conn in (rotation, other_worker)))
                assert sorted(counts) == [0, 1]
                assert await rewrap.run_rewrap(rotation, settings) == 0
                row = await rotation.fetchrow("SELECT * FROM runtime.provider_connections WHERE id=$1", UUID(first["id"]))
                scope = provider_connections.CredentialScope(str(ws), str(row["owner_id"]), "openai", first["id"],
                                                            first["generation"])
                assert row["generation"] == first["generation"] and row["key_version"] == "v2"
                assert provider_connections.decrypt_key(settings, scope, row) == CANARY
                assert await rotation.fetchval("SELECT state FROM runtime.provider_connections WHERE id=$1",
                                               UUID(other["id"])) == "revoked"
                assert await rewrap.run_rewrap(rotation, settings.model_copy(update={"byok_key_version": "missing"})) == 1
                assert not await rotation.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM runtime.provider_connections WHERE workspace_id=$1 AND key_version='v1')", ws
                )

    asyncio.run(scenario())
