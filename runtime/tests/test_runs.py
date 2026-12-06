import asyncio
import base64
import json
import os
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
import asyncpg

from app import runs
from app.main import app


@pytest.mark.parametrize(("claims", "expected"), [
    ({}, ("week", 10)),
    ({"limits": {"runs_per_day": 1}}, ("week", 1)),
    ({"plan": "free", "limits": {"runs_per_day": 15}}, ("week", 10)),
    ({"plan": "free", "limits": {"runs_per_week": 10, "history_days": 7}}, ("week", 10)),
    ({"plan": "pro", "limits": {"runs_per_day": 60}}, ("day", 60)),
])
def test_read_signed_run_limits(claims, expected):
    assert runs._run_quota(claims) == expected


@pytest.mark.parametrize("limits", [
    None, {}, [], {"runs_per_day": True}, {"runs_per_day": "15"},
    {"runs_per_day": 15.0}, {"runs_per_day": 0}, {"runs_per_day": 60},
    {"runs_per_week": 10, "runs_per_day": 15}, {"runs_per_week": True}, {"runs_per_week": 11},
])
def test_reject_malformed_signed_run_limits(limits):
    with pytest.raises(HTTPException) as error:
        runs._run_quota({"limits": limits})
    assert error.value.status_code == 403


@pytest.mark.parametrize("claims", [
    {"plan": "enterprise"}, {"plan": "pro"}, {"plan": "pro", "limits": {"runs_per_week": 10}},
    {"plan": "pro", "limits": {"runs_per_day": 60, "runs_per_week": 10}},
])
def test_quota_requires_a_consistent_plan(claims):
    with pytest.raises(HTTPException, match="invalid run limits"):
        runs._run_quota(claims)


def test_weekly_window_resets_on_monday_even_across_years():
    sunday = datetime(2023, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    monday = sunday + timedelta(seconds=1)
    assert runs._usage_window(sunday, "week") == (sunday.date(), sunday.date() - timedelta(days=6), monday)
    assert runs._usage_window(monday, "week") == (monday.date(), monday.date(), monday + timedelta(days=7))
    assert runs._usage_window(sunday, "day") == (sunday.date(), sunday.date(), monday)


@pytest.mark.parametrize(("path", "chunks", "declared", "expected"), [
    ("/runs", [b'{"input":', b'"fixture"}'], None, 201),
    ("/runs", [b"{}"], "524289", 413),
    ("/runs", [b" " * 262144, b" " * 262145], "2", 413),
    ("/runs", [b"\xff"], None, 422),
    ("/runs", [br'{"input":"\ud800"}'], None, 422),
    ("/runs", [br'{"input":"\u0000"}'], None, 422),
    ("/runs", [b"[" * 2000 + b"]" * 2000], None, 422),
    ("/approvals/fixture", [b" " * 8193], None, 413),
    ("/approvals/fixture", [b'{"decision":'], None, 422),
])
def test_runtime_bounds_json_before_reservation(monkeypatch, path, chunks, declared, expected):
    pool = _Pool()
    scope = {"ws": str(uuid4()), "sub": str(uuid4()), "demo": "governed-agent"}
    monkeypatch.setattr(runs, "_claims_from_request", lambda *args, **kwargs: scope)
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(runs, "get_settings", lambda: SimpleNamespace(
        legacy_inference_enabled=True, nvidia_model="fixture",
        max_active_runs=8, max_active_runs_per_workspace=2,
    ))
    monkeypatch.setattr(runs, "_schedule_worker", lambda *args: None)
    headers = {"Content-Type": "application/json"}
    if declared:
        headers["Content-Length"] = declared
    response = TestClient(app).post(path, content=iter(chunks), headers=headers)
    assert response.status_code == expected
    assert len(pool.connection.runs) == len(pool.connection.usage) == (1 if expected == 201 else 0)


class _Acquire:
    def __init__(self, pool):
        self.pool = pool

    async def __aenter__(self):
        return self.pool.connection

    async def __aexit__(self, *_):
        return False


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class _Connection:
    def __init__(self):
        self.runs = {}
        self.events = {}
        self.approvals = {}
        self.usage = {}

    def transaction(self):
        return _Transaction()

    async def execute(self, query, *args):
        sql = " ".join(query.split())
        if sql.startswith(("DELETE FROM runtime.event_stream_leases", "INSERT INTO runtime.event_stream_leases")):
            return
        if sql.startswith("SELECT pg_advisory_xact_lock"):
            return
        if sql.startswith("INSERT INTO runtime.usage_daily"):
            workspace, day = args
            self.usage[(workspace, day)] = self.usage.get((workspace, day), 0) + 1
        elif sql.startswith("INSERT INTO runtime.runs"):
            run_id, workspace_id, user_id, demo, model, owner, guardrail_policy = args
            self.runs[run_id] = {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "demo": demo,
                "status": "queued",
                "model": model,
                "worker_id": owner,
                "guardrail_policy": guardrail_policy,
            }
        elif sql.startswith("INSERT INTO runtime.approvals"):
            approval_id, run_id, workspace_id, tool, arguments, expires_in = args
            self.approvals[approval_id] = {
                "id": approval_id,
                "run_id": run_id,
                "workspace_id": workspace_id,
                "tool": tool,
                "arguments": json.loads(arguments),
                "status": "pending",
                "decided_by": None,
                "expires_at": datetime.now(timezone.utc) + timedelta(seconds=expires_in),
            }
        elif sql.startswith("INSERT INTO runtime.run_events"):
            run_id, seq, event_type, payload = args
            self.events.setdefault(run_id, []).append(
                {
                    "run_id": run_id,
                    "seq": seq,
                    "type": event_type,
                    "payload": json.loads(payload),
                    "created_at": datetime.now(timezone.utc),
                }
            )
        elif sql.startswith("UPDATE runtime.runs SET status = $2, ended_at = now()"):
            run_id, outcome, tokens_in, tokens_out = args
            self.runs[run_id]["status"] = outcome
            for key, value in (("tokens_in", tokens_in), ("tokens_out", tokens_out)):
                if value is not None:
                    self.runs[run_id][key] = value
        elif sql.startswith("UPDATE runtime.runs SET status = $2"):
            run_id, run_status = args
            self.runs[run_id]["status"] = run_status
        elif sql.startswith("UPDATE runtime.runs SET status = 'completed'"):
            run_id, tokens_in, tokens_out = args
            self.runs[run_id].update(
                status="completed",
                tokens_in=tokens_in,
                tokens_out=tokens_out,
            )
        elif sql.startswith("UPDATE runtime.approvals SET status = $2"):
            approval_id, decision, arguments, decided_by = args
            approval = self.approvals[approval_id]
            approval.update(
                status=decision,
                arguments=json.loads(arguments),
                decided_by=decided_by,
            )
        elif "UPDATE runtime.approvals SET status = 'expired'" in sql:
            if "run_id = $1" in sql:
                for approval in self.approvals.values():
                    if approval["run_id"] == args[0] and approval["status"] == "pending":
                        approval["status"] = "expired"
            else:
                self.approvals[args[0]]["status"] = "expired"
        else:
            raise AssertionError(f"Unexpected execute: {sql}")

    async def fetchval(self, query, *args):
        sql = " ".join(query.split())
        if sql == "SELECT accepting AND billing_safe FROM runtime.admission_control":
            return True
        if sql.startswith("SELECT guardrail_policy FROM runtime.runs"):
            return self.runs.get(args[0], {}).get("guardrail_policy")
        if sql.startswith("SELECT inference->>'mode' FROM runtime.runs"):
            return None  # The in-memory harness models historical unbound runs.
        if sql.startswith("SELECT r.id FROM runtime.runs"):
            approval = self.approvals.get(args[0])
            return approval["run_id"] if approval and approval["workspace_id"] == args[1] else None
        if sql.startswith("INSERT INTO runtime.approvals"):
            approval_id, run_id, workspace_id, tool, arguments, risk, expires_in = args
            await self.execute("INSERT INTO runtime.approvals", approval_id, run_id, workspace_id, tool, arguments, expires_in)
            return self.approvals[approval_id]["expires_at"]
        if sql == "SELECT clock_timestamp()":
            return datetime.now(timezone.utc)
        if "sum(runs)" in sql:
            workspace, first, today = args
            return sum(count for (scope, day), count in self.usage.items() if scope == workspace and first <= day <= today)
        if sql.startswith("SELECT worker_id ="):
            run_id, owner = args
            return self.runs[run_id].get("worker_id") == owner
        if sql.startswith("SELECT count(*) FROM runtime.runs"):
            return sum(
                run["status"] in {"queued", "running", "waiting"} and (not args or run["workspace_id"] == args[0])
                for run in self.runs.values()
            )
        if "SELECT events.payload ->> 'python'" in sql:
            run_id, workspace, author = args
            run = self.runs.get(run_id)
            if not run or (run["workspace_id"], run["user_id"]) != (workspace, author):
                return None
            return next((
                event["payload"]["python"] for event in self.events.get(run_id, [])
                if event["type"] == "workflow.source"
            ), None)
        if "SELECT id FROM runtime.runs" in sql:
            run = self.runs.get(args[0])
            return args[0] if run else None
        if "COALESCE(MAX(seq)" in sql:
            return len(self.events.get(args[0], [])) + 1
        if "SELECT status FROM runtime.runs" in sql:
            return self.runs[args[0]]["status"]
        if "UPDATE runtime.approvals SET status = 'expired'" in sql:
            approval = self.approvals.get(args[0])
            if approval and approval["status"] == "pending":
                approval["status"] = "expired"
                return args[0]
            return None
        raise AssertionError(f"Unexpected fetchval: {sql}")

    async def fetchrow(self, query, *args):
        sql = " ".join(query.split())
        if "FROM runtime.workspace_guardrails" in sql:
            return None
        if "FROM runtime.event_stream_leases" in sql:
            return {"total": 0, "workspace": 0}
        if "FROM runtime.workflow_checkpoints" in sql:
            return None
        if sql.startswith("SELECT status, worker_id, guardrail_policy FROM runtime.runs"):
            run = self.runs.get(args[0])
            return {"status": run["status"], "worker_id": run.get("worker_id"),
                    "guardrail_policy": run.get("guardrail_policy")} if run else None
        if sql.startswith("INSERT INTO runtime.run_events"):
            run_id, seq, event_type, payload = args
            event = {
                "run_id": run_id,
                "seq": seq,
                "type": event_type,
                "payload": json.loads(payload),
                "created_at": datetime.now(timezone.utc),
            }
            self.events.setdefault(run_id, []).append(event)
            return {"created_at": event["created_at"]}
        if "FROM runtime.runs WHERE id = $1 AND workspace_id" in sql:
            run = self.runs.get(args[0])
            if run and run["workspace_id"] == args[1]:
                return {"status": run["status"], "user_id": run["user_id"]}
            return None
        if "FROM runtime.runs WHERE id = $1" in sql:
            run = self.runs.get(args[0])
            if run:
                return {
                    "workspace_id": run["workspace_id"],
                    "user_id": run["user_id"],
                    "status": run["status"],
                }
            return None
        if "FROM runtime.approvals" in sql:
            approval = self.approvals.get(args[0])
            if not approval or approval["workspace_id"] != args[1]:
                return None
            return {**approval, "expired": approval["expires_at"] <= datetime.now(timezone.utc)}
        raise AssertionError(f"Unexpected fetchrow: {sql}")

    async def fetch(self, query, *args):
        sql = " ".join(query.split())
        if sql.startswith("SELECT r.id FROM runtime.runs r"):
            return [{"id": run_id} for run_id, run in self.runs.items()
                    if run["status"] in {"queued", "running", "waiting"}]
        if "LEFT JOIN LATERAL" in sql:
            run_id, after_seq = args
            state = self.runs[run_id]["status"]
            return [
                {**event, "status": state}
                for event in self.events.get(run_id, [])
                if event["seq"] > after_seq
            ][:100] or [{"seq": None, "status": state}]
        raise AssertionError(f"Unexpected fetch: {sql}")


class _Pool:
    def __init__(self):
        self.connection = _Connection()

    def acquire(self):
        return _Acquire(self)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _token(private_key, workspace_id: str, *, demo="governed-agent", **overrides) -> str:
    payload_data = json.dumps(
        {
            "sub": str(uuid4()),
            "ws": workspace_id,
            "demo": demo,
            "plan": "free",
            "exp": time.time() + 300,
            "jti": str(uuid4()),
            **overrides,
        }
    ).encode()
    payload = _b64(payload_data)
    signature = private_key.sign(payload_data)
    return f"{payload}.{_b64(signature)}"


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _source_token(key, workspace, actor, run_id, **overrides):
    now = int(time.time())
    claims = {"sub": actor, "run_id": run_id, "iat": now, "exp": now + 30,
              "purpose": "source:read", "aud": "legible-runtime", **overrides}
    return _token(key, workspace, **claims)


def test_workflow_source_requires_a_separate_run_bound_grant(monkeypatch):
    pool = _Pool()
    key = Ed25519PrivateKey.generate()
    public_key = _b64(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    ))
    workspace = str(uuid4())
    actor = str(uuid4())
    author = _token(key, workspace, sub=actor)
    teammate = _token(key, workspace)
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(runs, "get_settings", lambda: SimpleNamespace(
        runtime_token_public_key=public_key, nvidia_model="test-model", max_active_runs=8, max_active_runs_per_workspace=2,
    ))
    monkeypatch.setattr("app.main.close_pool", _no_op)
    monkeypatch.setattr("app.main.recover_interrupted_runs", _no_op)

    async def workflow(run_id, _task, _graph, _agents, emit, set_status, *, finish, pause, resume):
        await finish(run_id, "completed", {"output": "done"})

    monkeypatch.setattr(runs, "execute_workflow", workflow)
    with TestClient(app) as client:
        response = client.post("/runs", headers=_auth(author), json={
            "kind": "workflow", "input": "test",
            "graph": {
                "nodes": [{"id": "a", "type": "start"}, {"id": "b", "type": "end"}],
                "edges": [{"id": "edge", "source": "a", "target": "b"}],
            },
        })
        assert response.status_code == 201
        url = f"/runs/{response.json()['run_id']}/events"
        stream = client.get(url, headers=_auth(author))
        assert "event: workflow.source_available\n" in stream.text
        assert "Verbatim source modules" not in stream.text
        assert '"python"' not in stream.text
        replay = client.get(url, headers={**_auth(author), "Last-Event-ID": "1"})
        assert "event: workflow.source_available\n" in replay.text
        assert '"python"' not in replay.text
        shared = client.get(url, headers=_auth(teammate))
        assert "event: run.completed" in shared.text
        assert "event: workflow.source" not in shared.text
        run_id = response.json()["run_id"]
        source_url = f"/runs/{run_id}/source"
        events = pool.connection.events[run_id]
        snapshot = next(e["payload"]["python"] for e in events if e["type"] == "workflow.source")
        count = len(events)
        status_before = pool.connection.runs[run_id].copy()
        grant = _auth(_source_token(key, workspace, actor, run_id))
        for _ in range(2):
            result = client.get(source_url, headers=grant)
            assert result.content == snapshot.encode()
            assert result.headers["cache-control"] == "private, no-store"
        denied = client.get(source_url, headers=_auth(author))
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "private, no-store"
        assert client.get(source_url, headers=_auth(_source_token(key, workspace, str(uuid4()), run_id))).status_code == 404
        assert client.get(source_url, headers=_auth(_source_token(key, str(uuid4()), actor, run_id))).status_code == 404
        assert client.get(source_url, headers=_auth(_source_token(key, workspace, actor, "wrong-run"))).status_code == 404
        assert client.get(source_url, headers=_auth(_source_token(key, workspace, actor, run_id, exp=int(time.time()) + 60))).status_code == 401
        assert client.post("/runs", headers=grant, json={"input": "test"}).status_code == 403
        assert client.post("/approvals/unrelated", headers=grant, json={"decision": "approved"}).status_code == 403
        assert client.get(url, headers=grant).status_code == 403
        assert client.get(source_url).status_code == 401
        assert len(events) == count
        assert pool.connection.runs[run_id] == status_before
        assert pool.connection.approvals == {}
        pool.connection.runs["old-run"] = status_before.copy()
        assert client.get("/runs/old-run/source", headers=_auth(_source_token(key, workspace, actor, "old-run"))).status_code == 404


def test_persisted_run_stream_and_resume(monkeypatch) -> None:
    pool = _Pool()
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    workspace_id = str(uuid4())
    token = _token(private_key, workspace_id)

    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(
        runs,
        "get_settings",
        lambda: SimpleNamespace(
            runtime_token_public_key=_b64(public_key),
            nvidia_model="test-model",
            max_active_runs=8,
            max_active_runs_per_workspace=2,
        ),
    )

    async def fake_agent(run_id, _task_input, emit, set_status, *, finish, approval_writes):
        await emit(run_id, "message.delta", {"text": "Order checked."})
        await finish(run_id, "completed", {"tokens_in": 3, "tokens_out": 4})

    monkeypatch.setattr(runs, "execute_governed_agent", fake_agent)
    monkeypatch.setattr("app.main.close_pool", _no_op)
    monkeypatch.setattr("app.main.recover_interrupted_runs", _no_op)

    with TestClient(app) as client:
        response = client.post(
            "/runs",
            headers=_auth(token),
            json={"input": "Check order 4821."},
        )
        assert response.status_code == 201
        run_id = response.json()["run_id"]
        for _ in range(50):
            if pool.connection.runs[run_id]["status"] == "completed":
                break
            time.sleep(0.01)

        stream = client.get(f"/runs/{run_id}/events", headers=_auth(token))
        assert stream.status_code == 200
        assert "event: run.started" in stream.text
        assert "event: message.delta" in stream.text
        assert "event: run.completed" in stream.text
        assert "event: stream.end" in stream.text

        resumed = client.get(
            f"/runs/{run_id}/events",
            headers={**_auth(token), "Last-Event-ID": "1"},
        )
        assert "event: run.started" not in resumed.text
        assert "event: message.delta" in resumed.text

        wrong_workspace = _token(private_key, str(uuid4()))
        hidden = client.get(
            f"/runs/{run_id}/events",
            headers=_auth(wrong_workspace),
        )
        assert hidden.status_code == 404


def test_approval_is_workspace_scoped_and_validates_edits(monkeypatch) -> None:
    pool = _Pool()
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    workspace_id = str(uuid4())
    approval_id = "approval_test"
    pool.connection.approvals[approval_id] = {
        "id": approval_id,
        "run_id": "run_test",
        "tool": "orders.refund",
        "arguments": {"order_id": "4821", "amount": "49.90"},
        "status": "pending",
        "workspace_id": workspace_id,
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=10),
    }
    token = _token(private_key, workspace_id)
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(
        runs,
        "get_settings",
        lambda: SimpleNamespace(runtime_token_public_key=_b64(public_key)),
    )
    monkeypatch.setattr("app.main.close_pool", _no_op)
    monkeypatch.setattr("app.main.recover_interrupted_runs", _no_op)

    with TestClient(app) as client:
        invalid = client.post(
            f"/approvals/{approval_id}",
            headers=_auth(token),
            json={
                "decision": "edited",
                "arguments": {"order_id": "4821", "amount": "49.9"},
            },
        )
        assert invalid.status_code == 422
        assert pool.connection.approvals[approval_id]["status"] == "pending"

        approved = client.post(
            f"/approvals/{approval_id}",
            headers=_auth(token),
            json={"decision": "approved"},
        )
        assert approved.status_code == 200
        assert pool.connection.approvals[approval_id]["status"] == "approved"

        duplicate = client.post(
            f"/approvals/{approval_id}",
            headers=_auth(token),
            json={"decision": "rejected"},
        )
        assert duplicate.status_code == 409

        wrong_workspace = _token(private_key, str(uuid4()))
        hidden = client.post(
            f"/approvals/{approval_id}",
            headers=_auth(wrong_workspace),
            json={"decision": "approved"},
        )
        assert hidden.status_code == 404


def test_restart_marks_active_runs_failed_and_expires_approvals(monkeypatch) -> None:
    pool = _Pool()
    pool.connection.runs["run_interrupted"] = {
        "workspace_id": str(uuid4()),
        "user_id": str(uuid4()),
        "status": "waiting",
    }
    pool.connection.approvals["approval_interrupted"] = {
        "id": "approval_interrupted",
        "run_id": "run_interrupted",
        "workspace_id": pool.connection.runs["run_interrupted"]["workspace_id"],
        "tool": "orders.refund",
        "arguments": {"order_id": "4821", "amount": "49.90"},
        "status": "pending",
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
    }
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))

    asyncio.run(runs.recover_interrupted_runs())

    assert pool.connection.runs["run_interrupted"]["status"] == "failed"
    assert pool.connection.approvals["approval_interrupted"]["status"] == "expired"
    assert pool.connection.events["run_interrupted"][0]["payload"]["code"] == "runtime_restarted"


def test_terminal_transition_is_atomic_and_idempotent(monkeypatch):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Run transition tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=2, max_size=2)
        run_id = f"terminal_{uuid4().hex}"
        monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
        try:
            await pool.execute(
                """INSERT INTO runtime.runs (id, workspace_id, user_id, demo, status)
                   VALUES ($1, $2, $3, 'governed-agent', 'running')""",
                run_id, uuid4(), uuid4(),
            )
            insert_event = runs._insert_event

            async def fail_after_insert(*args):
                await insert_event(*args)
                raise RuntimeError("fixture: fail inside terminal transaction")

            with monkeypatch.context() as patch:
                patch.setattr(runs, "_insert_event", fail_after_insert)
                with pytest.raises(runs.TerminalWriteError):
                    await runs.finish_run(run_id, "completed", {"tokens_in": 7})
            assert await pool.fetchval("SELECT status FROM runtime.runs WHERE id = $1", run_id) == "running"
            assert not await pool.fetchval("SELECT count(*) FROM runtime.run_events WHERE run_id = $1", run_id)

            await asyncio.gather(*(
                runs.finish_run(run_id, "completed", {"tokens_in": 7}) for _ in range(2)
            ))
            await runs.finish_run(run_id, "failed", {})
            row = await pool.fetchrow("SELECT status, tokens_in, ended_at FROM runtime.runs WHERE id = $1", run_id)
            assert row["status"] == "completed" and row["tokens_in"] == 7 and row["ended_at"]
            events = await pool.fetch("SELECT type FROM runtime.run_events WHERE run_id = $1", run_id)
            assert [event["type"] for event in events] == ["run.completed"]
        finally:
            await pool.execute("DELETE FROM runtime.runs WHERE id = $1", run_id)
            await pool.close()

    asyncio.run(scenario())


def test_stream_drains_batches_and_observes_terminal_commit_after_empty_poll(monkeypatch):
    pool = _Pool()
    run_id = "run_stream"
    workspace, user = str(uuid4()), str(uuid4())
    pool.connection.runs[run_id] = {"workspace_id": workspace, "user_id": user, "status": "running"}
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(runs, "_claims_from_request", lambda request: {"ws": workspace, "sub": user})
    request = SimpleNamespace(headers={}, is_disconnected=lambda: _async_value(False))
    reads = []
    fetch = pool.connection.fetch
    fetchval = pool.connection.fetchval

    async def fetch_and_commit(sql, *args):
        reads.append(args[1])
        snapshot = await fetch(sql, *args)
        if len(reads) == 1:
            for i in range(1, 205):
                await runs._insert_event(pool.connection, run_id, "message.delta", {"text": str(i)})
            await runs.finish_run(run_id, "completed", {})
        return snapshot

    async def reject_split_read(sql, *args):
        if sql == "SELECT status FROM runtime.runs WHERE id = $1":
            raise AssertionError("Idle poll must read status and events together")
        return await fetchval(sql, *args)

    monkeypatch.setattr(pool.connection, "fetch", fetch_and_commit)
    monkeypatch.setattr(pool.connection, "fetchval", reject_split_read)

    async def scenario():
        response = await runs.run_events(run_id, request)
        frames = [frame async for frame in response.body_iterator]
        assert frames[0] == ": keep-alive\n\n"
        assert len(frames) == 207
        assert frames[-2].startswith("id: 205\nevent: run.completed")
        assert frames[-1] == 'event: stream.end\ndata: {"status": "completed"}\n\n'
        assert reads == [0, 0, 100, 200, 205]
        request.headers["last-event-id"] = "205"
        reopened = await runs.run_events(run_id, request)
        assert [frame async for frame in reopened.body_iterator] == [frames[-1]]

    asyncio.run(scenario())


def test_agent_time_limit_persists_a_terminal_failure(monkeypatch) -> None:
    from app.demos import governed_agent

    pool = _Pool()
    run_id = "run_timeout"
    pool.connection.runs[run_id] = {
        "workspace_id": str(uuid4()),
        "user_id": str(uuid4()),
        "status": "running",
    }
    statuses = []
    events = []

    async def emit(_run_id, event_type, payload):
        events.append((event_type, payload))
        return {}

    async def set_status(_run_id, run_status, *, finished=False):
        statuses.append((run_status, finished))

    monkeypatch.setattr(governed_agent, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(governed_agent, "_MAX_DURATION_SECONDS", 0)

    asyncio.run(
        governed_agent.execute_governed_agent(
            run_id,
            "Check the order.",
            emit,
            set_status,
        )
    )

    assert statuses == [("failed", True)]
    assert events == [
        (
            "run.failed",
            {
                "code": "time_limit",
                "message": "The run exceeded its execution time limit.",
            },
        )
    ]


@pytest.mark.parametrize(
    ("decision", "expected_status", "expected_tools"),
    [
        ("approved", "completed", ["orders.lookup", "orders.refund"]),
        ("rejected", "failed", ["orders.lookup"]),
    ],
)
def test_governed_agent_pauses_before_refund_and_resumes_after_decision(
    monkeypatch,
    decision,
    expected_status,
    expected_tools,
) -> None:
    from app.demos import governed_agent

    pool = _Pool()
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    workspace_id = str(uuid4())
    token = _token(private_key, workspace_id)
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(governed_agent, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(
        runs,
        "get_settings",
        lambda: SimpleNamespace(
            runtime_token_public_key=_b64(public_key),
            nvidia_model="test-model",
            max_active_runs=8,
            max_active_runs_per_workspace=2,
        ),
    )
    calls = iter(
        [
            {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "lookup_call",
                                    "function": {
                                        "name": "orders_lookup",
                                        "arguments": '{"order_id":"4821"}',
                                    },
                                }
                            ]
                        }
                    }
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
            },
            {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "refund_call",
                                    "function": {
                                        "name": "orders_refund",
                                        "arguments": '{"order_id":"4821","amount":"49.90"}',
                                    },
                                }
                            ]
                        }
                    }
                ],
                "usage": {"prompt_tokens": 6, "completion_tokens": 2},
            },
            {
                "choices": [
                    {"message": {"content": "The mock refund was completed."}}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7},
            },
        ]
    )

    async def fake_completion(_messages, *, tools=True):
        assert tools is True
        return next(calls)

    monkeypatch.setattr(governed_agent, "_request_completion", fake_completion)
    executed_tools = []
    execute_tool = governed_agent._execute_mock_tool

    def track_tool(tool, arguments):
        executed_tools.append(tool)
        return execute_tool(tool, arguments)

    monkeypatch.setattr(governed_agent, "_execute_mock_tool", track_tool)
    monkeypatch.setattr("app.main.close_pool", _no_op)
    monkeypatch.setattr("app.main.recover_interrupted_runs", _no_op)

    with TestClient(app) as client:
        started = client.post(
            "/runs",
            headers=_auth(token),
            json={"input": "Check order 4821 and request its full refund."},
        )
        assert started.status_code == 201
        run_id = started.json()["run_id"]

        approval_id = None
        for _ in range(100):
            pending = [
                approval
                for approval in pool.connection.approvals.values()
                if approval["run_id"] == run_id and approval["status"] == "pending"
            ]
            if pending:
                approval_id = pending[0]["id"]
                break
            time.sleep(0.01)

        assert approval_id is not None
        assert executed_tools == ["orders.lookup"]
        assert pool.connection.runs[run_id]["status"] == "waiting"
        decider = str(uuid4())
        approved = client.post(
            f"/approvals/{approval_id}",
            headers=_auth(_token(private_key, workspace_id, sub=decider)),
            json={"decision": decision},
        )
        assert approved.status_code == 200

        for _ in range(100):
            if pool.connection.runs[run_id]["status"] == expected_status:
                break
            time.sleep(0.01)
        assert pool.connection.runs[run_id]["status"] == expected_status
        assert executed_tools == expected_tools

        stream = client.get(f"/runs/{run_id}/events", headers=_auth(token))
        events = stream.text
        resolved = [event for event in pool.connection.events[run_id] if event["type"] == "approval.resolved"]
        assert len(resolved) == 1 and resolved[0]["payload"]["decided_by"] == decider
        assert events.index("event: approval.required") < events.index("event: approval.resolved")
        if decision == "approved":
            assert events.index("event: approval.resolved") < events.index(
                "event: tool.completed", events.index("event: approval.resolved")
            )
            assert "The mock refund was completed." in events
        else:
            assert "event: run.failed" in events


async def _async_value(value):
    return value


async def _no_op():
    return None
