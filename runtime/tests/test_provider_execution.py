import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import time
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import main, model_requests, provider_connections, provider_routing, runs
from app.config import Settings
from app.demos import governed_agent
from app.hosted_budget import reserve_attempt
from app.provider_connections import CredentialScope, decrypt_key, encrypt_key
from app.provider_cooldowns import active_cooldown, cooldown_scope, record_cooldown, retry_deadline
from app.provider_usage import provider_usage_summary
from app.providers import Route, adapter_for, approved_routes
from tests.test_runs import _Pool, _async_value, _auth, _b64, _no_op, _token


CANARY = "synthetic-user-provider-key-NOT-REAL"


def test_usage_summary_distinguishes_unknown_partial_zero_and_other_funding():
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        conn = await asyncpg.connect(url)
        run_id = f"usage_{uuid4().hex}"
        zero = {"status": "reported", "known_tokens": 0}
        unknown = {"status": "unknown", "known_tokens": None}
        try:
            assert await provider_usage_summary(conn, run_id, "byok", completed=True) == {"input": zero, "output": zero}
            for in_tokens, out_tokens, outcome in [(None, None, "not_dispatched"), (0, None, "usage_unknown")]:
                await conn.execute(
                    """INSERT INTO runtime.byok_model_attempts
                       (id,run_id,provider_id,model_id,revision,reserved_tokens,input_tokens,output_tokens,outcome)
                       VALUES ($1,$2,'openai','fixture','v1',8192,$3,$4,$5)""",
                    uuid4(), run_id, in_tokens, out_tokens, outcome,
                )
            assert await provider_usage_summary(conn, run_id, "byok", completed=True) == {
                "input": zero, "output": unknown,
            }
            for in_tokens, out_tokens in [(None, None), (10, 4)]:
                await conn.execute(
                    """INSERT INTO runtime.hosted_model_attempts
                       (id,run_id,workspace_id,month,model,provider_id,clearance_revision,tariff,reserved_microusd,
                        input_tokens,output_tokens)
                       VALUES ($1,$2,$3,current_date,'fixture','groq','v1','verified_zero',0,$4,$5)""",
                    uuid4(), run_id, uuid4(), in_tokens, out_tokens,
                )
            assert await provider_usage_summary(conn, run_id, "hosted_free", completed=True) == {
                "input": {"status": "partial", "known_tokens": 10},
                "output": {"status": "partial", "known_tokens": 4},
            }
        finally:
            await conn.execute("DELETE FROM runtime.byok_model_attempts WHERE run_id=$1", run_id)
            await conn.execute("DELETE FROM runtime.hosted_model_attempts WHERE run_id=$1", run_id)
            await conn.close()

    asyncio.run(scenario())


def test_cooldown_store_parses_retry_after_without_early_release():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert retry_deadline("120", now) == now + timedelta(minutes=2)
    assert retry_deadline("Thu, 01 Jan 2026 00:02:00 GMT", now) == now + timedelta(minutes=2)
    assert retry_deadline("0", now) == now + timedelta(seconds=1)
    assert retry_deadline("bad", now) == now + timedelta(minutes=1)
    assert retry_deadline("9" * 5000, now) == "indefinite"


def test_cooldown_store_is_monotonic_and_isolated_on_real_database():
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=3)
        connection = uuid4()
        route = Route.model_validate(fixture_route(quota_scope=str(connection)))
        hosted = cooldown_scope("hosted_free", route)
        byok = cooldown_scope("byok", route, connection, 1)
        try:
            deadlines = await asyncio.gather(*(record_cooldown(pool, hosted, value) for value in ("60", "120")))
            assert await active_cooldown(pool, hosted) == max(deadlines)
            assert await active_cooldown(pool, byok) is None
            await record_cooldown(pool, byok, None)
            assert await active_cooldown(pool, cooldown_scope("byok", route, connection, 2)) is None
            await pool.execute("UPDATE runtime.provider_cooldowns SET retry_at=clock_timestamp() WHERE scope=$1",
                               hosted[-1])
            assert await active_cooldown(pool, hosted) is None
        finally:
            await pool.execute("DELETE FROM runtime.provider_cooldowns WHERE scope=ANY($1::text[])", [hosted[-1], byok[-1]])
            await pool.close()

    asyncio.run(scenario())


def fixture_route(provider="openai", model="fixture-chat", **overrides):
    return {**dict(provider_id=provider, model_id=model, modes=["byok", "hosted_free"], status="approved",
                revision="fixture-a", expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                disclosure="Synthetic fixture", supports_tools=True, max_input_tokens=8192, max_output_tokens=1000,
                tariff="verified_zero", no_billable_overflow=True, quota_scope="fixture-account",
                requests_per_minute=10, tokens_per_minute=1_000_000, requests_per_day=10,
                tokens_per_day=1_000_000), **overrides}


def test_paid_secondary_requires_independent_approval(monkeypatch):
    settings = Settings(
        provider_routes=[fixture_route("groq", "free", priority=1),
                         fixture_route("openai", "paid", priority=2, tariff="verified_paid")],
        hosted_provider_keys={"groq": CANARY, "openai": CANARY},
        hosted_model_rates={"openai:paid": dict(input_microusd_per_million=100000,
            output_microusd_per_million=200000, max_billable_input_tokens=8192, max_billable_output_tokens=1000)},
        hosted_run_budget_microusd=10_000, hosted_workspace_month_budget_microusd=10_000,
        hosted_global_month_budget_microusd=10_000,
    )

    def pin():
        return asyncio.run(provider_routing.pin_selection(None, settings, {}, "hosted_free", None, tools=True))

    assert [route.model_id for route in pin().routes] == ["free"]
    settings.provider_routes[1]["allow_paid_fallback"] = True
    binding = pin()
    assert [route.model_id for route in binding.routes] == ["free", "paid"]
    monkeypatch.setattr(provider_routing, "get_settings", lambda: settings)
    reservations, calls = [], []

    async def reserve(*args, route):
        reservations.append(route.model_id)

    monkeypatch.setattr(provider_routing, "reserve_attempt", reserve)
    monkeypatch.setattr(provider_routing, "active_cooldown", lambda *_: _async_value(None))

    async def provider(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == "free":
            return httpx.Response(503)
        return httpx.Response(200, json={"model": model, "choices": [{"message": {"content": "Fixture"}}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(model_requests.httpx, "AsyncClient",
                        lambda **options: client(transport=httpx.MockTransport(provider), **options))

    def complete(pinned):
        token = model_requests.inference_targets.set(provider_routing.dispatch_targets(None, "fixture", uuid4(), pinned))
        try:
            return asyncio.run(model_requests._request_with_budget({"model": "fixture", "messages": []}))
        finally:
            model_requests.inference_targets.reset(token)

    targets = provider_routing.dispatch_targets(None, "fixture", uuid4(), binding)
    assert complete(binding)["_trace"]["model"] == "paid"
    assert reservations == ["free", "paid"]
    assert calls == ["free", "paid"]
    settings.provider_routes[1]["allow_paid_fallback"] = False
    assert [t.model for t in provider_routing.dispatch_targets(None, "fixture", uuid4(), binding)] == ["free"]
    with pytest.raises(model_requests.ProviderUnavailable):
        asyncio.run(targets[1].authorize(700))
    with pytest.raises(model_requests.ModelRequestError):
        complete(binding)
    assert calls == ["free", "paid", "free"] and reservations == calls


def test_rate_limit_holds_dispatch_and_isolates_the_other_account(monkeypatch):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=3)
        workspace, actor, owner = uuid4(), uuid4(), uuid4()
        signing_key = Ed25519PrivateKey.generate()
        first_scope, other_scope = str(uuid4()), str(uuid4())
        run_id = f"cooldown_{uuid4().hex}"
        settings = Settings(
            runtime_token_public_key=_b64(signing_key.public_key().public_bytes_raw()),
            hosted_provider_keys={"openai": CANARY, "groq": CANARY},
            provider_routes=[fixture_route("openai", "primary", quota_scope=first_scope, priority=1),
                             fixture_route("groq", "secondary", quota_scope=other_scope, priority=2)],
        )
        monkeypatch.setattr(provider_routing, "get_settings", lambda: settings)
        monkeypatch.setattr(runs, "get_settings", lambda: settings)
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        monkeypatch.setattr(governed_agent, "get_pool", lambda: _async_value(pool))
        schedule_worker = runs._schedule_worker
        monkeypatch.setattr(runs, "_schedule_worker", lambda *args: None)
        requests = []
        rate_limit_again = False

        async def provider(request):
            requests.append(json.loads(request.content)["model"])
            if requests == ["primary"] or rate_limit_again:
                return httpx.Response(429, headers={"Retry-After": "120"}, text="synthetic untrusted body")
            return httpx.Response(200, json={"model": requests[-1], "choices": [{"message": {"content": "Fixture"}}],
                                             "usage": {"prompt_tokens": 5, "completion_tokens": 0}})

        client = httpx.AsyncClient
        monkeypatch.setattr(model_requests.httpx, "AsyncClient",
                            lambda **opts: client(transport=httpx.MockTransport(provider), **opts))

        async def complete(selection=None, *, db=pool):
            binding = await provider_routing.pin_selection(None, settings, {}, "hosted_free", selection, tools=False)
            token = model_requests.inference_targets.set(provider_routing.dispatch_targets(db, run_id, owner, binding))
            try:
                return await model_requests._request_with_budget({"model": "fixture", "messages": []})
            finally:
                model_requests.inference_targets.reset(token)

        try:
            await pool.execute(
                """INSERT INTO runtime.runs(id,workspace_id,user_id,demo,status,worker_id,lease_until)
                   VALUES ($1,$2,$3,'governed-agent','running',$4,clock_timestamp()+interval '5 minutes')""",
                run_id, workspace, actor, owner,
            )
            mode_body = {"input": "fixture", "funding_mode": "hosted_free",
                         "model_selection": {"provider_id": "openai", "model_id": "primary"},
                         "request_id": str(uuid4())}
            auth = _auth(_token(signing_key, str(workspace), sub=str(actor)))
            async with client(transport=httpx.ASGITransport(app=main.app), base_url="http://runtime") as api:
                admitted = await api.post("/runs", headers=auth, json=mode_body)
                assert admitted.status_code == 201, admitted.text
            with pytest.raises(model_requests.ProviderRateLimited) as first:
                await complete()
            assert first.value.retry_at and requests == ["primary"]
            async with client(transport=httpx.ASGITransport(app=main.app), base_url="http://runtime") as api:
                rejection = await api.post("/runs", headers=auth, json={**mode_body, "request_id": str(uuid4())})
                assert rejection.status_code == 429 and rejection.headers["Retry-After"]
                assert rejection.json()["detail"]["code"] == "provider_rate_limited"
                assert (await api.post("/runs", headers=auth, json=mode_body)).json() == admitted.json()
            assert await pool.fetchval("SELECT sum(runs) FROM runtime.usage_daily WHERE workspace_id=$1", workspace) == 1
            assert await provider_routing.hosted_routes_available(pool, settings)
            await record_cooldown(pool, ("hosted_free", "groq", other_scope), "20")
            assert not await provider_routing.hosted_routes_available(pool, settings)
            await pool.execute("DELETE FROM runtime.provider_cooldowns WHERE scope=$1", other_scope)
            pinned = await provider_routing.pin_selection(pool, settings, {}, "hosted_free", None, tools=False)
            promoted = await provider_routing.playable_binding(pool, settings, pinned)
            assert promoted.secondary_only and [route.model_id for route in promoted.routes] == ["secondary"]
            assert tuple(await pool.fetchrow(
                """SELECT tariff,settled_microusd FROM runtime.hosted_model_attempts WHERE run_id=$1""", run_id,
            )) == ("verified_zero", None)
            async with asyncpg.create_pool(url, min_size=1, max_size=1) as restarted:
                with pytest.raises(model_requests.ProviderRateLimited):
                    await complete(db=restarted)
            assert requests == ["primary"]
            other = provider_routing.ModelSelection(provider_id="groq", model_id="secondary")
            await complete(other)
            await pool.execute("UPDATE runtime.provider_cooldowns SET retry_at=clock_timestamp() WHERE scope=$1",
                               first_scope)
            await complete()
            assert requests == ["primary", "secondary", "primary"]
            await pool.execute("UPDATE runtime.runs SET status='completed' WHERE id=$1", run_id)
            rate_limit_again = True
            monkeypatch.setattr(runs, "_schedule_worker", schedule_worker)
            graph = {
                "nodes": [{"id": "s", "type": "start"}, {"id": "m", "type": "llm", "config": {"prompt": "{{input}}"}},
                          {"id": "e", "type": "end"}],
                "edges": [{"id": "a", "source": "s", "target": "m"}, {"id": "b", "source": "m", "target": "e"}],
            }
            async with client(transport=httpx.ASGITransport(app=main.app), base_url="http://runtime") as api:
                started = await api.post("/runs", headers=auth, json={
                    **mode_body, "request_id": str(uuid4()), "kind": "workflow", "graph": graph,
                })
                assert started.status_code == 201, started.text
                trace = await api.get(f"/runs/{started.json()['run_id']}/events", headers=auth)
                assert "provider_rate_limited" in trace.text and "retry_at" in trace.text
                assert "synthetic untrusted body" not in trace.text and CANARY not in trace.text
        finally:
            await pool.execute("DELETE FROM runtime.provider_cooldowns WHERE scope=ANY($1::text[])",
                               [first_scope, other_scope])
            await pool.execute(
                """DELETE FROM runtime.provider_quota_reservations WHERE attempt_id IN
                   (SELECT id FROM runtime.hosted_model_attempts WHERE workspace_id=$1)""", workspace,
            )
            await pool.execute("DELETE FROM runtime.hosted_model_attempts WHERE workspace_id=$1", workspace)
            await pool.execute("DELETE FROM runtime.runs WHERE workspace_id=$1", workspace)
            await pool.execute("DELETE FROM runtime.usage_daily WHERE workspace_id=$1", workspace)
            await pool.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("scope", "mode", "status"), [
    ({}, "hosted_free", 201), ({"funding_modes": ["hosted_free"]}, "hosted_free", 201),
    ({"funding_modes": ["byok"]}, "hosted_free", 403),
    ({"funding_modes": None}, "hosted_free", 403),
    ({"funding_modes": ["hosted_free", []]}, "hosted_free", 403),
    ({"funding_modes": []}, "hosted_free", 403),
    ({}, "byok", 403), ({"funding_modes": ["hosted_free"]}, "byok", 403),
])
def test_funding_scope_applies_to_new_signed_admissions(monkeypatch, scope, mode, status):
    from fastapi.testclient import TestClient

    pool, key = _Pool(), Ed25519PrivateKey.generate()
    settings = Settings(runtime_token_public_key=_b64(key.public_key().public_bytes_raw()),
                        legacy_inference_enabled=True, byok_enabled=True)
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(runs, "get_settings", lambda: settings)
    monkeypatch.setattr(runs, "_schedule_worker", lambda *args: None)
    auth = _auth(_token(key, str(uuid4()), **scope))
    body = {"input": "fixture"}
    if mode == "byok":
        body["funding_mode"] = mode
    response = TestClient(main.app).post("/runs", headers=auth, json=body)
    assert response.status_code == status, response.text
    assert len(pool.connection.usage) == (status == 201)


@pytest.mark.parametrize("fault", ["missing_price", "missing_key", "zero_cap", "small_cap", "ceiling", "capacity"])
def test_static_eligibility_excludes_unusable_hosted_routes_before_admission(monkeypatch, fault):
    tariff = fixture_route(tariff="verified_paid")
    rates = dict(input_microusd_per_million=100000, output_microusd_per_million=200000,
                 max_billable_input_tokens=8192, max_billable_output_tokens=1000)
    if fault == "ceiling":
        rates["max_billable_output_tokens"] = 999
    if fault == "capacity":
        tariff["tokens_per_minute"] = 9000
    key, pool = Ed25519PrivateKey.generate(), _Pool()
    settings = Settings(
        runtime_token_public_key=_b64(key.public_key().public_bytes_raw()), provider_routes=[tariff],
        hosted_provider_keys={} if fault == "missing_key" else {"openai": CANARY},
        hosted_model_rates={} if fault == "missing_price" else {"openai:fixture-chat": rates},
        hosted_run_budget_microusd={"zero_cap": 0, "small_cap": 10}.get(fault, 10_000),
        hosted_workspace_month_budget_microusd=10_000, hosted_global_month_budget_microusd=10_000,
    )
    assert not approved_routes(settings, "hosted_free")
    assert approved_routes(settings, "byok")
    from fastapi.testclient import TestClient
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(runs, "get_settings", lambda: settings)
    monkeypatch.setattr(provider_connections, "get_settings", lambda: settings)
    client = TestClient(main.app)
    assert client.get("/provider-catalog").json() == {"routes": []}
    response = client.post("/runs", headers=_auth(_token(key, str(uuid4()))), json={
        "input": "fixture", "funding_mode": "hosted_free",
        "model_selection": {"provider_id": "openai", "model_id": "fixture-chat"},
    })
    assert response.status_code == 422 and not pool.connection.usage


def test_gateway_is_pinned_and_unknown_or_expired_routes_stay_disabled():
    route = Route.model_validate(fixture_route("openrouter", "openai/fixture", upstream="openai", serving_name="OpenAI"))
    adapter = adapter_for(route)
    payload = adapter.payload({"model": route.model_id, "messages": [], "max_tokens": 75})
    assert payload["provider"] == {"only": ["openai"], "allow_fallbacks": False,
                                   "require_parameters": True, "data_collection": "deny"}
    assert payload["max_completion_tokens"] == 75
    adapter.validate_identity({"model": route.model_id, "provider": "OpenAI"}, route.model_id)
    with pytest.raises(ValueError, match="gateway upstream"):
        adapter.validate_identity({"model": route.model_id, "provider": "unlisted"}, route.model_id)
    for invalid in [
        {"tariff": "unknown"}, {"no_billable_overflow": False}, {"status": "disabled"},
        {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
    ]:
        assert not approved_routes(Settings(provider_routes=[{**fixture_route(), **invalid}],
                                            hosted_provider_keys={"openai": CANARY}), "hosted_free")
    assert not approved_routes(Settings(provider_routes=[fixture_route(), fixture_route()]), "byok")


def test_ciphertext_is_bound_to_generation_and_workspace_with_key_rotation():
    scope = CredentialScope(str(uuid4()), str(uuid4()), "openai", str(uuid4()), 1)
    settings = Settings(byok_keyring={"v1": "1a" * 32, "v2": "2b" * 32})
    cipher, nonce, version = encrypt_key(settings, scope, CANARY)
    row = {"ciphertext": cipher, "nonce": nonce, "key_version": version}
    assert CANARY.encode() not in cipher
    assert encrypt_key(settings, scope, CANARY)[1] != nonce
    assert decrypt_key(settings.model_copy(update={"byok_key_version": "v2"}), scope, row) == CANARY
    for foreign in [CredentialScope(str(uuid4()), scope.owner, scope.provider, scope.connection, 1),
                    CredentialScope(scope.workspace, scope.owner, scope.provider, scope.connection, 2)]:
        with pytest.raises(model_requests.ProviderUnavailable):
            decrypt_key(settings, foreign, row)


def test_verified_zero_still_reserves_shared_provider_capacity():
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=3)
        owner, workspace, actor = uuid4(), uuid4(), uuid4()
        run_ids = [f"zero_fixture_{uuid4().hex}" for _ in range(2)]
        config = {**fixture_route("groq", "fixture-free"), "quota_scope": f"fixture-{uuid4().hex}", "requests_per_day": 1}
        route = Route.model_validate(config)
        settings = Settings()
        try:
            for run in run_ids:
                await pool.execute(
                    """INSERT INTO runtime.runs(id,workspace_id,user_id,demo,status,worker_id,lease_until)
                       VALUES($1,$2,$3,'governed-agent','running',$4,clock_timestamp()+interval '5 minutes')""",
                    run, workspace, actor, owner,
                )
            with pytest.raises(model_requests.HostedBudgetError):
                await reserve_attempt(pool, settings, run_ids[0], owner, route.model_id, 700,
                                      route=route.model_copy(update={"tariff": "unknown"}))
            result = await asyncio.gather(*(reserve_attempt(
                pool, settings, run, owner, route.model_id, 700, route=route,
            ) for run in run_ids), return_exceptions=True)
            assert sum(isinstance(value, model_requests.ProviderCapacityUnavailable) for value in result) == 1
            await next(value for value in result if not isinstance(value, Exception)).settle(None)
            with pytest.raises(model_requests.ProviderCapacityUnavailable):
                await reserve_attempt(pool, settings, run_ids[0], owner, route.model_id, 700, route=route)
            rows = await pool.fetch(
                """SELECT m.reserved_microusd,q.reserved_tokens,q.settled_tokens
                   FROM runtime.hosted_model_attempts m JOIN runtime.provider_quota_reservations q ON q.attempt_id=m.id
                   WHERE m.workspace_id=$1""", workspace,
            )
            assert [tuple(row) for row in rows] == [(0, 9192, None)]
        finally:
            await pool.execute(
                """DELETE FROM runtime.provider_quota_reservations WHERE attempt_id IN
                   (SELECT id FROM runtime.hosted_model_attempts WHERE workspace_id=$1)""", workspace,
            )
            await pool.execute("DELETE FROM runtime.hosted_model_attempts WHERE workspace_id=$1", workspace)
            await pool.execute("DELETE FROM runtime.runs WHERE workspace_id=$1", workspace)
            await pool.close()

    asyncio.run(scenario())


def test_funding_ledgers_and_credential_handoff_on_real_database(monkeypatch):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=1, max_size=6)
        workspace, actor, outsider = (str(uuid4()) for _ in range(3))
        key = Ed25519PrivateKey.generate()
        settings = Settings(
            database_url=url,
            runtime_token_public_key=_b64(key.public_key().public_bytes_raw()),
            byok_enabled=True, byok_daily_limit=2, byok_keyring={"v1": "ab" * 32},
            provider_routes=[fixture_route(), fixture_route("groq", "fixture-groq")],
            hosted_provider_keys={"groq": "synthetic-platform-key"},
        )
        for module in (main, runs, governed_agent):
            if hasattr(module, "get_pool"):
                monkeypatch.setattr(module, "get_pool", lambda: _async_value(pool))
        monkeypatch.setattr(main, "close_pool", _no_op)
        for module in (runs, model_requests, provider_routing, provider_connections, governed_agent):
            monkeypatch.setattr(module, "get_settings", lambda: settings)
        client_class = httpx.AsyncClient
        calls = []
        blocked_method = None
        omit_next_usage = False
        dispatch_entered, allow_headers = asyncio.Event(), asyncio.Event()
        switches = await pool.fetchrow("SELECT accepting,billing_safe FROM runtime.admission_control")

        async def provider(request):
            nonlocal omit_next_usage
            if request.method == blocked_method:
                dispatch_entered.set()
                await allow_headers.wait()
            if request.method == "GET":
                return httpx.Response(200)
            calls.append((request.url.host, request.headers["Authorization"]))
            model = json.loads(request.content)["model"]
            usage = {} if omit_next_usage else {"prompt_tokens": 12, "completion_tokens": 5}
            omit_next_usage = False
            return httpx.Response(200, json={
                "model": model, "choices": [{"message": {"content": "Synthetic provider reply"}}],
                "usage": usage,
            })

        monkeypatch.setattr(model_requests.httpx, "AsyncClient",
                            lambda **kwargs: client_class(transport=httpx.MockTransport(provider), **kwargs))

        def signed(purpose="run", ws=workspace, who=actor, modes=None, **claims):
            now = int(time.time())
            return _auth(_token(key, ws, sub=who, purpose=purpose, aud="legible-runtime", iat=now,
                                exp=now + 30, funding_modes=["hosted_free", "byok"] if modes is None else modes,
                                **claims))

        start_graph = {"nodes": [{"id": "s", "type": "start"},
                                 {"id": "m", "type": "llm", "config": {"prompt": "{{input}}"}},
                                 {"id": "e", "type": "end"}],
                       "edges": [{"id": "a", "source": "s", "target": "m"}, {"id": "b", "source": "m", "target": "e"}]}
        run_body = {"kind": "workflow", "input": "Synthetic work", "graph": start_graph}

        async def terminal(client, run_id):
            result = await client.get(f"/runs/{run_id}/events", headers=signed(), timeout=6)
            assert result.status_code == 200
            return result.text

        async def pending_approval(run_id):
            async with asyncio.timeout(5):
                while True:
                    pending = await pool.fetchval(
                        "SELECT id FROM runtime.approvals WHERE run_id=$1 AND status='pending'", run_id,
                    )
                    if pending:
                        return pending
                    await asyncio.sleep(0.01)

        try:
            async with client_class(transport=httpx.ASGITransport(app=main.app), base_url="http://runtime") as client:
                assert (await client.post("/provider-connections", headers=signed(),
                                          json={"api_key": CANARY})).status_code == 403
                grant = signed("providers:save", provider="openai")
                saved = await client.post("/provider-connections", headers=grant, json={"api_key": CANARY})
                assert saved.status_code == 200 and CANARY not in saved.text
                connection = saved.json()["id"]
                assert (await client.post("/provider-connections", headers=grant, json={"api_key": CANARY})).status_code == 409
                foreign_list = await client.get("/provider-connections", headers=signed("providers:list", who=outsider))
                assert foreign_list.json() == {"connections": []}
                selection = {"provider_id": "openai", "model_id": "fixture-chat", "connection_id": connection,
                             "connection_generation": saved.json()["generation"],
                             "consent_revisions": {"openai:fixture-chat": Route.model_validate(
                                 settings.provider_routes[0],
                             ).consent_revision}}
                request = {**run_body, "funding_mode": "byok", "model_selection": selection, "request_id": str(uuid4())}
                stale = await client.post("/runs", headers=signed(), json={
                    **request, "model_selection": {**selection, "connection_generation": 2},
                })
                assert stale.status_code == 422 and not calls
                foreign = await client.post("/runs", headers=signed(who=outsider), json=request)
                assert foreign.status_code == 422
                started = await client.post("/runs", headers=signed(modes=["byok"]), json=request)
                assert started.status_code == 201, started.text
                trace = await terminal(client, started.json()["run_id"])
                assert "run.completed" in trace and "byok" in trace and CANARY not in trace
                assert (await client.post("/runs", headers=signed(), json={
                    **request, "funding_mode": "hosted_free",
                })).status_code == 409
                assert await pool.fetchval("SELECT sum(runs) FROM runtime.usage_daily WHERE workspace_id=$1::uuid", workspace) is None
                assert await pool.fetchval("SELECT sum(runs) FROM runtime.byok_usage_daily WHERE workspace_id=$1::uuid", workspace) == 1
                assert await pool.fetchval("SELECT count(*) FROM runtime.hosted_model_attempts WHERE workspace_id=$1::uuid", workspace) == 0
                hosted = await client.post("/runs", headers=signed(), json={**run_body, "funding_mode": "hosted_free",
                    "model_selection": {"provider_id": "groq", "model_id": "fixture-groq"}})
                assert hosted.status_code == 201, hosted.text
                persisted = await pool.fetchval("SELECT inference FROM runtime.runs WHERE id=$1", hosted.json()["run_id"])
                assert "consent_revisions" not in json.loads(persisted)
                persisted = await pool.fetchval("SELECT inference FROM runtime.runs WHERE id=$1", started.json()["run_id"])
                assert json.loads(persisted)["consent_revisions"] == selection["consent_revisions"]
                assert "run.completed" in await terminal(client, hosted.json()["run_id"])
                assert calls == [("api.openai.com", "Bearer " + CANARY), ("api.groq.com", "Bearer synthetic-platform-key")]
                assert tuple(await pool.fetchrow(
                    """SELECT tariff,reserved_microusd,settled_microusd FROM runtime.hosted_model_attempts
                       WHERE workspace_id=$1::uuid""", workspace,
                )) == ("verified_zero", 0, 0)
                other = await client.post("/provider-connections", headers=signed("providers:save", provider="groq"),
                                          json={"api_key": CANARY})
                assert other.status_code == 200
                blocked_method = "GET"
                metadata = asyncio.create_task(client.post(
                    f"/provider-connections/{connection}/test",
                    headers=signed("providers:test", connection=connection),
                ))
                try:
                    await asyncio.wait_for(dispatch_entered.wait(), 3)
                    busy = await client.post("/provider-connections", headers=signed("providers:save", provider="openai"),
                                             json={"api_key": "fixture-replacement"})
                    assert busy.status_code == 409 and busy.json() == {"code": "connection_busy"}
                    unrelated = other.json()["id"]
                    assert (await client.delete(f"/provider-connections/{unrelated}", headers=signed(
                        "providers:revoke", connection=unrelated,
                    ))).status_code == 200
                finally:
                    allow_headers.set()
                    assert (await metadata).json() == {"status": "connected"}
                    allow_headers.clear()
                    dispatch_entered.clear()
                # Hosted-only pause must not disallow the second BYOK admission,
                # and revocation must still be enforced after an approval restart.
                await pool.execute("UPDATE runtime.admission_control SET billing_safe=false")
                assert (await client.post("/runs", headers=signed(), json={**run_body,
                    "funding_mode": "hosted_free"})).status_code == 503
                guarded = {
                    **request, "request_id": str(uuid4()), "graph": {
                        "nodes": [start_graph["nodes"][0], start_graph["nodes"][1],
                                  {"id": "refund", "type": "tool", "config": {
                                      "tool": "orders.refund", "approval": "ask",
                                      "arguments": {"order_id": "4821", "amount": "49.90"},
                                  }}, {"id": "after", "type": "llm", "config": {"prompt": "Summarize."}},
                                  start_graph["nodes"][2]],
                        "edges": [{"id": str(i), "source": source, "target": target}
                                  for i, (source, target) in enumerate(zip(
                                      ["s", "m", "refund", "after"], ["m", "refund", "after", "e"],
                                  ))],
                    },
                }
                pending_id = None
                async with main.lifespan(main.app):
                    blocked_method = "POST"
                    second = await client.post("/runs", headers=signed(), json=guarded)
                    assert second.status_code == 201, second.text
                    paused = second.json()["run_id"]
                    try:
                        await asyncio.wait_for(dispatch_entered.wait(), 3)
                        busy = await client.delete(f"/provider-connections/{connection}", headers=signed(
                            "providers:revoke", connection=connection,
                        ))
                        assert busy.status_code == 409 and busy.json() == {"code": "connection_busy"}
                    finally:
                        blocked_method = None
                        allow_headers.set()
                    pending_id = await pending_approval(paused)
                    over_quota = await client.post("/runs", headers=signed(), json={**request, "request_id": str(uuid4())})
                    assert over_quota.status_code == 429
                    assert over_quota.json()["detail"]["code"] == "byok_platform_quota_exhausted"
                revoked = await client.delete(f"/provider-connections/{connection}", headers=signed(
                    "providers:revoke", connection=connection))
                assert revoked.status_code == 200
                async with main.lifespan(main.app):
                    approved = await client.post(f"/approvals/{pending_id}", headers=signed(), json={"decision": "approved"})
                    assert approved.status_code == 200
                    trace = await terminal(client, paused)
                    assert "run.failed" in trace and "provider_unavailable" in trace and CANARY not in trace
                    assert trace.count("event: tool.completed") == 1
                    assert len(calls) == 3
                replay = await client.post("/runs", headers=signed(modes=["hosted_free"]), json=request)
                assert replay.status_code == 201 and replay.json() == {
                    "run_id": started.json()["run_id"], "status": "completed",
                }
                denied = await client.post("/runs", headers=signed(), json={**request, "request_id": str(uuid4())})
                assert denied.status_code == 422 and CANARY not in denied.text
                assert await pool.fetchval("SELECT sum(runs) FROM runtime.byok_usage_daily WHERE workspace_id=$1::uuid", workspace) == 2
                settings.byok_daily_limit = 3
                new = await client.post("/provider-connections", headers=signed("providers:save", provider="openai"),
                                        json={"api_key": CANARY})
                omit_next_usage = True
                async with main.lifespan(main.app):
                    incomplete = await client.post("/runs", headers=signed(), json={
                        **guarded, "request_id": str(uuid4()),
                         "model_selection": {**selection, "connection_id": new.json()["id"],
                                             "connection_generation": new.json()["generation"]},
                    })
                    assert incomplete.status_code == 201, incomplete.text
                    resumed_id = incomplete.json()["run_id"]
                    approval_id = await pending_approval(resumed_id)
                async with main.lifespan(main.app):
                    assert (await client.post(f"/approvals/{approval_id}", headers=signed(),
                                              json={"decision": "approved"})).status_code == 200
                    result = await terminal(client, resumed_id)
                    assert result.count("event: tool.completed") == 1
                    assert "run.completed" in result and "provider_usage_summary" in result
                    summary = json.loads(await pool.fetchval(
                        "SELECT provider_usage_summary FROM runtime.runs WHERE id=$1", resumed_id,
                    ))
                    assert summary == {"input": {"status": "partial", "known_tokens": 12},
                                       "output": {"status": "partial", "known_tokens": 5}}
                    assert await pool.fetchval(
                        "SELECT sum(runs) FROM runtime.byok_usage_daily WHERE workspace_id=$1::uuid", workspace,
                    ) == 3
        finally:
            await pool.execute("UPDATE runtime.admission_control SET accepting=$1,billing_safe=$2",
                               switches["accepting"], switches["billing_safe"])
            for query in (
                "DELETE FROM runtime.provider_quota_reservations WHERE attempt_id IN (SELECT id FROM runtime.hosted_model_attempts WHERE workspace_id=$1::uuid)",
                "DELETE FROM runtime.hosted_model_attempts WHERE workspace_id=$1::uuid",
                "DELETE FROM runtime.byok_model_attempts WHERE run_id IN (SELECT id FROM runtime.runs WHERE workspace_id=$1::uuid)",
                "DELETE FROM runtime.runs WHERE workspace_id=$1::uuid",
                "DELETE FROM runtime.usage_daily WHERE workspace_id=$1::uuid",
                "DELETE FROM runtime.byok_usage_daily WHERE workspace_id=$1::uuid",
                "DELETE FROM runtime.provider_connection_events WHERE workspace_id=$1::uuid",
                "DELETE FROM runtime.provider_connections WHERE workspace_id=$1::uuid",
            ):
                await pool.execute(query, workspace)
            await pool.close()

    asyncio.run(scenario())
