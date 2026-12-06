"""Start real runs and restart runtime workers against the same disposable database."""

import asyncio
import json
import os
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import main, runs
from app.demos import governed_agent
from tests.test_builder import _edge, _graph, _node
from tests.test_runs import _async_value, _auth, _b64, _no_op, _source_token, _token


@pytest.mark.parametrize(("kind", "case"), [
    ("tool", "approve after restart"), ("agent", "decision before restart"),
    ("tool", "reject"), ("tool", "edit"), ("agent", "expiry"),
    ("agent", "consecutive waits"), ("tool", "invalid version"),
    ("tool", "worker lost after commit"), ("tool", "workspace floor"), ("agent", "workspace floor"),
])
def test_restart_recovers_workflow_approvals(monkeypatch, kind, case):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LEGIBLE_TEST_DATABASE_URL to a migrated disposable database")
    if urlsplit(url).path != "/legible_test":
        raise RuntimeError("Recovery tests require a disposable database named legible_test")

    async def scenario():
        pool = await asyncpg.create_pool(url, min_size=2, max_size=8)
        workspace = uuid4()
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        actor = str(uuid4())
        start_headers = _auth(_token(key, str(workspace), sub=actor))
        decision_headers = _auth(_token(key, str(workspace)))
        decision_actor = runs.verify_token(decision_headers["Authorization"][7:], _b64(public))["sub"]
        model_requests = []
        tool_calls = 2 if case == "consecutive waits" else 1
        live_model_entered, release_live_model = asyncio.Event(), asyncio.Event()
        arguments = {"order_id": "4821", "amount": "1.00" if case == "edit" else "49.90"}
        workspace_floor = case == "workspace floor"
        if workspace_floor:
            await pool.execute(
                """INSERT INTO runtime.workspace_guardrails VALUES ($1, 'block', true, 1)""", workspace,
            )

        async def model(messages, **kwargs):
            if messages[1]["content"] == "live worker":
                live_model_entered.set()
                await release_live_model.wait()
                return {"choices": [{"message": {"content": "Live worker finished"}}]}
            model_requests.append(len(messages))
            if len(model_requests) == 1:
                message = {"role": "assistant", "tool_calls": [
                    {"id": f"refund-{i}", "function": {
                        "name": "orders_refund", "arguments": json.dumps(arguments),
                    }} for i in range(tool_calls)
                ]}
            else:
                assert len([message for message in messages if message["role"] == "tool"]) == tool_calls
                message = {"role": "assistant", "content": "Refund workflow done."}
            return {"choices": [{"message": message}], "usage": {"prompt_tokens": 2, "completion_tokens": 1}}

        for module in (runs, governed_agent):
            monkeypatch.setattr(module, "get_pool", lambda: _async_value(pool))
        monkeypatch.setattr(main, "close_pool", _no_op)
        monkeypatch.setattr(runs, "get_settings", lambda: SimpleNamespace(
            runtime_token_public_key=_b64(public), nvidia_model="fixture", max_active_runs=8,
            max_active_runs_per_workspace=2,
        ))
        monkeypatch.setattr(governed_agent, "_request_completion", model)
        action = (
            _node("action", "agent", agentId="refund") if kind == "agent" else
            _node("action", "tool", tool="orders.refund",
                  approval="auto" if workspace_floor else "ask", arguments=arguments)
        )
        graph = _graph([_node("start", "start"), action, _node("end", "end")],
                       [_edge("start", "action"), _edge("action", "end")])

        async def until(query, *args, condition=bool):
            async with asyncio.timeout(10):
                while True:
                    value = await pool.fetchval(query, *args)
                    if condition(value):
                        return value
                    await asyncio.sleep(0.02)

        async def pending(run_id):
            return await until(
                """SELECT a.id FROM runtime.approvals a JOIN runtime.runs r ON r.id = a.run_id
                   WHERE r.id = $1 AND r.status = 'waiting' AND a.status = 'pending'""", run_id,
            )

        async def terminal(run_id):
            return await until("SELECT status FROM runtime.runs WHERE id = $1", run_id,
                               condition=runs._TERMINAL.__contains__)

        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://runtime") as client:
                async def decide(approval_id, decision="approved", **options):
                    return await client.post(f"/approvals/{approval_id}", headers=decision_headers,
                                             json={"decision": decision, **options})

                async with main.lifespan(main.app):
                    started = await client.post("/runs", headers=start_headers, json={
                        "kind": "workflow", "input": "Refund order 4821.", "graph": graph.model_dump(),
                        "agents": {"refund": {"name": "Refund", "system_prompt": "Check the order.",
                                               "tools": ["orders.refund"],
                                               "approval": {"orders.refund": "auto"} if workspace_floor else {},
                                               }} if kind == "agent" else {},
                    })
                    assert started.status_code == 201, started.text
                    run_id = started.json()["run_id"]
                    approval_id = await pending(run_id)
                    assert await pool.fetchval("SELECT worker_id FROM runtime.runs WHERE id = $1", run_id) is None

                if case in {"decision before restart", "worker lost after commit"}:
                    with monkeypatch.context() as patch:
                        patch.setattr(runs, "_dispatch_workflow_resume", lambda *args: _async_value(None))
                        assert (await decide(approval_id)).status_code == 200
                    if case == "worker lost after commit":
                        assert await runs._claim_workflow_resume(run_id) is not None
                        await pool.execute("UPDATE runtime.runs SET lease_until = clock_timestamp() WHERE id = $1", run_id)
                if case == "invalid version":
                    await pool.execute("UPDATE runtime.workflow_checkpoints SET version = 2 WHERE run_id = $1", run_id)
                if workspace_floor:
                    await pool.execute(
                        """UPDATE runtime.workspace_guardrails
                           SET pii_mode = 'redact', require_refund_approval = false, revision = 2
                           WHERE workspace_id = $1""", workspace,
                    )

                async with main.lifespan(main.app):
                    if case not in {"decision before restart", "invalid version", "worker lost after commit"}:
                        assert await pending(run_id) == approval_id
                    if case == "approve after restart":
                        live = await client.post("/runs", headers=start_headers, json={"input": "live worker"})
                        assert live.status_code == 201
                        await asyncio.wait_for(live_model_entered.wait(), timeout=2)
                        await runs.recover_interrupted_runs()
                        release_live_model.set()
                        assert await terminal(live.json()["run_id"]) == "completed"
                        responses = await asyncio.gather(decide(approval_id), decide(approval_id))
                        assert sorted(response.status_code for response in responses) == [200, 409]
                    elif case == "consecutive waits":
                        assert (await decide(approval_id)).status_code == 200
                        second = await pending(run_id)
                        assert second != approval_id and len(model_requests) == 1
                        assert (await decide(second)).status_code == 200
                    elif case == "reject":
                        assert (await decide(approval_id, "rejected")).status_code == 200
                    elif workspace_floor:
                        canary = "synthetic-approval@example.test"
                        response = await decide(approval_id, "edited", arguments={"order_id": canary, "amount": "49.90"})
                        assert response.status_code == 422 and canary not in response.text
                        assert await pending(run_id) == approval_id
                        assert (await decide(approval_id)).status_code == 200
                    elif case == "edit":
                        assert (await decide(approval_id, "edited", arguments={"order_id": "4821", "amount": "49.9"})).status_code == 422
                        assert (await decide(approval_id, "edited", arguments={"order_id": "4821", "amount": "49.90"})).status_code == 200
                    elif case == "expiry":
                        # Let the active lifecycle's periodic scanner expire the request.
                        await pool.execute("UPDATE runtime.approvals SET expires_at = clock_timestamp() WHERE id = $1", approval_id)

                    result = await terminal(run_id)
                    expected = {
                        "reject": "failed", "expiry": "expired", "invalid version": "failed",
                        "worker lost after commit": "failed",
                    }.get(case, "completed")
                    assert result == expected
                    stream = await client.get(f"/runs/{run_id}/events", headers=start_headers)
                    assert f"event: run.{expected}" in stream.text
                    assert 'event: stream.end' in stream.text
                    source = await client.get(f"/runs/{run_id}/source", headers=_auth(
                        _source_token(key, str(workspace), actor, run_id),
                    ))
                    assert source.status_code == 200
                    assert "execute_workflow" in source.text
                    assert (await client.get(f"/runs/{run_id}/source", headers=decision_headers)).status_code == 403

                rows = await pool.fetch("SELECT type, payload FROM runtime.run_events WHERE run_id = $1 ORDER BY seq", run_id)
                assert [row["type"] for row in rows if row["type"].startswith("run.")][1:] == [f"run.{expected}"]
                assert sum(row["type"] == "workflow.source" for row in rows) == 1
                assert sum(row["type"] == "approval.required" for row in rows) == tool_calls
                expected_tools = tool_calls if expected == "completed" or case == "worker lost after commit" else 0
                assert sum(row["type"] == "tool.completed" for row in rows) == expected_tools
                if workspace_floor:
                    findings = [json.loads(row["payload"]) for row in rows if row["type"] == "guardrail.applied"]
                    assert {(event["action"], event["revision"]) for event in findings} == {
                        ("approval_required", 1), ("blocked", 1),
                    }
                    assert "synthetic-approval@" not in repr(rows)
                executions = await pool.fetch(
                    "SELECT result FROM runtime.workflow_tool_executions WHERE run_id = $1", run_id,
                )
                assert len(executions) == expected_tools and all(json.loads(row["result"])["success"] for row in executions)
                approvals = [json.loads(row["payload"]) for row in rows if row["type"] == "approval.resolved"]
                if approvals:
                    assert approvals[0]["approval_id"] == approval_id
                    assert approvals[0]["decided_by"] == (None if case == "expiry" else decision_actor)
                assert len(model_requests) == (0 if kind == "tool" else 2 if expected == "completed" else 1)
        finally:
            await pool.execute("DELETE FROM runtime.workspace_guardrails WHERE workspace_id = $1", workspace)
            await pool.execute("DELETE FROM runtime.runs WHERE workspace_id = $1", workspace)
            await pool.execute("DELETE FROM runtime.usage_daily WHERE workspace_id = $1", workspace)
            await pool.close()

    asyncio.run(scenario())
