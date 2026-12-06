import asyncio
import ast
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app import model_requests, runs
from app.demos import governed_agent
from app.guardrails import GuardrailBlocked, Guardrails, MAX_BYTES, Policy, enforcement
from app.main import app
from tests.test_model_requests import setup_client
from tests.test_runs import _Pool, _async_value, _auth, _b64, _no_op, _source_token, _token


EMAIL = "guardrail-canary@example.test"
CARD = "4242-4242-4242-4242"


def test_model_fallback_only_receives_masked_messages_and_returns_safe_fields(monkeypatch):
    outbound = []

    async def provider(request):
        outbound.append(json.loads(request.content))
        if len(outbound) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"choices": [{"message": {
            "content": f"Reply to {EMAIL}.", "reasoning_content": "discarded private field",
        }}], "raw": CARD})

    setup_client(monkeypatch, provider, fallback_model="secondary")
    with enforcement(Guardrails()) as guard:
        result = asyncio.run(model_requests.request_completion({
            "model": "primary", "messages": [{"role": "user", "content": f"Contact {EMAIL}"}],
        }))
        assert [request["messages"][0]["content"] for request in outbound] == ["Contact [EMAIL]"] * 2
        assert result["choices"][0]["message"]["content"] == "Reply to [EMAIL]."
        assert "reasoning_content" not in repr(result) and CARD not in repr(result) and EMAIL not in repr(guard.drain())


@pytest.mark.parametrize("reply", [
    {"content": CARD},
    {"tool_calls": [{"id": "call", "function": {"name": "orders_refund",
                                                 "arguments": json.dumps({"order_id": EMAIL})}}]},
    {"content": "x" * MAX_BYTES},
])
def test_blocked_model_reply_is_terminal_without_fallback(monkeypatch, reply):
    calls = []

    async def provider(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": reply}]})

    setup_client(monkeypatch, provider, fallback_model="secondary")
    with enforcement(Guardrails()):
        with pytest.raises(GuardrailBlocked) as failure:
            asyncio.run(model_requests.request_completion({"model": "primary", "messages": []}))
    assert len(calls) == 1
    assert EMAIL not in str(failure.value) and CARD not in str(failure.value)


def test_tool_result_reaches_trace_and_next_step_only_after_redaction(monkeypatch):
    monkeypatch.setattr(governed_agent, "_mock_tool_result", lambda *_: {"note": f"Contact {EMAIL}"})
    events = []

    async def emit(_run, kind, payload):
        events.append((kind, payload))

    with enforcement(Guardrails()):
        result = asyncio.run(governed_agent._invoke_tool(
            "run", "workspace", "actor", "orders.lookup", {"order_id": "4821"},
            risk="low", policy="allow", emit=emit, set_status=None,
        ))
    assert result == {"note": "Contact [EMAIL]"}
    assert EMAIL not in repr(events)


def test_admission_sanitizes_snapshot_and_block_consumes_no_quota(monkeypatch):
    pool = _Pool()
    key = Ed25519PrivateKey.generate()
    workspace, actor = str(uuid4()), str(uuid4())
    public = _b64(key.public_key().public_bytes_raw())
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr("app.demos.governed_agent.get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(runs, "get_settings", lambda: SimpleNamespace(
        runtime_token_public_key=public, nvidia_model="fixture", max_active_runs=8,
        max_active_runs_per_workspace=2,
    ))
    monkeypatch.setattr("app.main.close_pool", _no_op)
    monkeypatch.setattr("app.main.recover_interrupted_runs", _no_op)
    header = _auth(_token(key, workspace, sub=actor))
    workflow = {
        "kind": "workflow", "input": f"Email {EMAIL}",
        "graph": {"name": f"Run for {EMAIL}", "nodes": [
            {"id": "start", "type": "start"}, {"id": "end", "type": "end"},
        ], "edges": [{"id": "edge", "source": "start", "target": "end"}]},
    }
    with TestClient(app) as client:
        denied = client.post("/runs", headers=header, json={**workflow, "input": CARD})
        assert denied.status_code == 422 and CARD not in denied.text
        assert not pool.connection.runs and not pool.connection.usage
        started = client.post("/runs", headers=header, json=workflow)
        assert started.status_code == 201
        run_id = started.json()["run_id"]
        stream = client.get(f"/runs/{run_id}/events", headers=header).text
        assert "guardrail.applied" in stream and "[EMAIL]" in stream and EMAIL not in stream
        source = client.get(f"/runs/{run_id}/source", headers=_auth(_source_token(key, workspace, actor, run_id)))
        assert source.status_code == 200
        values = {n.targets[0].id: n.value for n in ast.parse(source.text).body
                  if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
        manifest = json.loads(ast.literal_eval(values["MANIFEST"]))
        assert manifest["graph"]["name"] == "Run for [EMAIL]"
        assert manifest["guardrails"] == Policy().snapshot()
