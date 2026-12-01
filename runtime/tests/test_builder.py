import asyncio
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app import builder, runs
from app.demos import governed_agent
from app.main import app
from tests.test_runs import _Pool, _async_value, _auth, _b64, _no_op, _token


def _setup(monkeypatch, pool):
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    workspace_id = str(uuid4())
    token = _token(private_key, workspace_id)
    _patch_pool(monkeypatch, pool)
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
    monkeypatch.setattr("app.main.close_pool", _no_op)
    monkeypatch.setattr("app.main.recover_interrupted_runs", _no_op)
    return token, workspace_id


def _patch_pool(monkeypatch, pool):
    monkeypatch.setattr(runs, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(governed_agent, "get_pool", lambda: _async_value(pool))


def _seed_run(pool, run_id, workspace_id):
    pool.connection.runs[run_id] = {
        "workspace_id": workspace_id,
        "user_id": str(uuid4()),
        "status": "running",
    }


def _events(pool, run_id):
    return pool.connection.events.get(run_id, [])


def _graph(nodes, edges, name="Test flow"):
    return builder.WorkflowGraph.model_validate(
        {"name": name, "nodes": nodes, "edges": edges}
    )


def _node(node_id, node_type, label=None, **config):
    return {
        "id": node_id,
        "type": node_type,
        "label": label or node_id,
        "config": config,
    }


def _edge(source, target, label=None):
    return {
        "id": f"{source}-{target}",
        "source": source,
        "target": target,
        "label": label,
    }


@pytest.mark.parametrize(
    ("selection", "allowed"), [(None, True), ([], False), ([0], False), ([1], True)],
)
def test_agent_loop_enforces_selected_tools(monkeypatch, selection, allowed):
    reply = {
        "role": "assistant",
        "tool_calls": [{
            "id": "refund-1",
            "function": {"name": "orders_refund", "arguments": '{"order_id":"4821","amount":"49.90"}'},
        }],
    }
    replies = iter([reply, {"content": "Done"}])
    emitted = []

    async def completion(messages, **kwargs):
        return {"choices": [{"message": next(replies)}]}

    async def emit(run_id, kind, payload):
        emitted.append((kind, payload))

    async def approve(run_id, workspace, user, tool, arguments, emit, set_status, *, node):
        assert allowed
        return "approved", arguments

    async def set_status(run_id, value):
        pass

    monkeypatch.setattr(governed_agent, "_request_completion", completion)
    schemas = None if selection is None else [governed_agent._TOOLS[i] for i in selection]
    messages = []
    asyncio.run(governed_agent._agent_loop(
        "run", messages, workspace_id="workspace", user_id="user",
        emit=emit, set_status=set_status, tool_schemas=schemas, finalize=False,
        local_approval=approve,
    ))
    events = {kind for kind, _ in emitted}
    if allowed:
        assert {"tool.requested", "tool.completed"} <= events
    else:
        assert "tool.denied" in events
        assert events.isdisjoint({"tool.requested", "approval.required", "tool.completed"})
        assert messages[-1]["tool_call_id"] == "refund-1"
        assert "error" in json.loads(messages[-1]["content"])


def test_model_deadline_failure_is_terminal_and_node_attributed(monkeypatch):
    from app.model_requests import ModelRequestError

    pool = _Pool()
    run_id, workspace_id = f"run_{uuid4().hex}", str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)
    emitted = []

    async def fail(*args, **kwargs):
        raise ModelRequestError("Model request exceeded its 60s budget.", [{"model": "primary", "error": "deadline exceeded"}])

    async def emit(rid, kind, payload):
        if kind == "run.failed":
            assert pool.connection.runs[rid]["status"] != "failed", "Terminal status must not close SSE before the failure event"
        emitted.append((kind, payload))

    async def status(rid, value, **kwargs):
        pool.connection.runs[rid]["status"] = value

    monkeypatch.setattr(builder, "_request_completion", fail)
    graph = _graph(
        [_node("start", "start"), _node("llm", "llm", prompt="test"), _node("end", "end")],
        [_edge("start", "llm"), _edge("llm", "end")],
    )
    asyncio.run(builder.execute_workflow(run_id, "test", graph, {}, emit, status))
    assert pool.connection.runs[run_id]["status"] == "failed"
    assert emitted[-1][0] == "run.failed"
    assert emitted[-1][1]["node"]["id"] == "llm"
    assert "60s budget" in emitted[-1][1]["message"]
    assert not any(kind == "run.completed" for kind, _ in emitted)


def test_workflow_terminal_write_failure_is_not_a_second_outcome(monkeypatch):
    pool = _Pool()
    run_id, workspace_id = f"run_{uuid4().hex}", str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)
    graph = _graph([_node("start", "start"), _node("end", "end")], [_edge("start", "end")])
    attempted = []

    async def finish(run_id, outcome, payload):
        attempted.append((outcome, payload["output"]))
        raise governed_agent.TerminalWriteError("fixture terminal write failure")

    async def emit(run_id, kind, payload):
        assert not kind.startswith("run.")

    with pytest.raises(governed_agent.TerminalWriteError):
        asyncio.run(builder.execute_workflow(run_id, "test", graph, {}, emit, _no_op, finish=finish))
    assert attempted == [("completed", "test")]


@pytest.mark.parametrize("kind", ["tool", "agent"])
@pytest.mark.parametrize("local", [False, True], ids=["hosted", "local"])
def test_workflow_resumes_prepared_tool_without_replay(monkeypatch, kind, local):
    pool = _Pool()
    run_id, workspace_id = f"run_{uuid4().hex}", str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)
    spec = builder.AgentSpec(name="Refund agent", system_prompt="Check the order.", tools=["orders.refund", "orders.lookup"])
    action = (
        _node("action", "agent", agentId="refund") if kind == "agent" else
        _node("action", "tool", tool="orders.refund", approval="ask", arguments={"order_id": "4821", "amount": "49.90"})
    )
    graph = _graph(
        [_node("start", "start"), action, _node("choose", "decision", mode="contains", value="success"),
         _node("yes", "end"), _node("no", "end")],
        [_edge("start", "action"), _edge("action", "choose"),
         _edge("choose", "yes", "yes"), _edge("choose", "no", "no")],
    )
    calls = [
        {"id": "refund", "function": {"name": "orders_refund", "arguments": '{"order_id":"4821","amount":"49.90"}'}},
        {"id": "lookup", "function": {"name": "orders_lookup", "arguments": '{"order_id":"4821"}'}},
    ]
    model_calls = []
    emitted, snapshots, outcomes = [], [], []
    clock = SimpleNamespace(now=0)
    for module in (builder, governed_agent):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(governed_agent, "_mock_tool_result", lambda tool, arguments: (
        {"success": True} if tool == "orders.refund" else {"found": True}
    ))

    async def model(messages, **kwargs):
        model_calls.append(len(messages))
        if len(model_calls) == 1:
            message = {"role": "assistant", "tool_calls": calls}
        else:
            assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["refund", "lookup"]
            assert json.loads(messages[-2]["content"]) == {"success": True}
            assert json.loads(messages[-1]["content"])["found"]
            message = {"content": "success"}
        return {"choices": [{"message": message}], "_trace": {"model": "fixture"},
                "usage": {"prompt_tokens": 3, "completion_tokens": 2}}

    async def emit(run_id, event, payload):
        emitted.append((event, payload))

    async def pause(snapshot):
        snapshots.append(snapshot.model_dump_json())

    async def finish(run_id, outcome, payload):
        outcomes.append((outcome, payload))

    async def approve(*args, **kwargs):
        clock.now += 300
        return "approved", None

    async def set_status(*args, **kwargs):
        pass

    async def scenario():
        monkeypatch.setattr(governed_agent, "_request_completion", model)
        args = (run_id, "original input", graph, {"refund": spec}, emit, set_status)
        if local:
            await builder.execute_workflow(*args, local_approval=approve, finish=finish)
            return
        await builder.execute_workflow(*args, pause=pause, finish=finish)
        assert not outcomes and len(snapshots) == 1
        assert not any(event == "tool.completed" for event, _ in emitted)
        snapshot = builder.WorkflowContinuation.model_validate_json(snapshots[0])
        assert snapshot.last == "original input" and snapshot.steps == 2
        assert snapshot.prepared.tool == "orders.refund"
        if kind == "agent":
            assert snapshot.agent.next_index == 1 and snapshot.agent.tokens_in == 3
        clock.now += 300
        await builder.execute_workflow(*args, pause=pause, resume=(snapshot, {"success": True}), finish=finish)

    asyncio.run(scenario())
    assert len(snapshots) == (0 if local else 1)
    assert [payload["tool"] for event, payload in emitted if event == "tool.requested"] == (
        ["orders.refund", "orders.lookup"] if kind == "agent" else ["orders.refund"]
    )
    assert [payload["node_id"] for event, payload in emitted
            if event == "workflow.step" and payload["status"] == "entered"] == ["start", "action", "choose", "yes"]
    assert len(model_calls) == (2 if kind == "agent" else 0)
    assert len(outcomes) == 1 and outcomes[0][0] == "completed"
    assert outcomes[0][1]["steps"] == 4 and outcomes[0][1]["tokens_in"] == (6 if kind == "agent" else 0)


def test_workflow_fallback_records_serving_model_and_completes(monkeypatch):
    import httpx
    from app import model_requests
    from app.config import Settings

    pool = _Pool()
    run_id, workspace_id = f"run_{uuid4().hex}", str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)
    emitted, requested = [], []
    settings = Settings(_env_file=None, nvidia_api_key="test-only", nvidia_model="primary", fallback_model="secondary")
    monkeypatch.setattr(model_requests, "get_settings", lambda: settings)
    monkeypatch.setattr(governed_agent, "get_settings", lambda: settings)

    async def handler(request):
        model = json.loads(request.content)["model"]
        requested.append(model)
        if model == "primary":
            return httpx.Response(429)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Recovered."}}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client(transport=httpx.MockTransport(handler)))

    async def emit(rid, kind, payload):
        emitted.append((kind, payload))

    async def status(rid, value, **kwargs):
        pool.connection.runs[rid]["status"] = value

    graph = _graph(
        [_node("start", "start"), _node("llm", "llm", prompt="test"), _node("end", "end")],
        [_edge("start", "llm"), _edge("llm", "end")],
    )
    asyncio.run(builder.execute_workflow(run_id, "test", graph, {}, emit, status))
    assert requested == ["primary", "secondary"]
    model = next(payload for kind, payload in emitted if kind == "model.completed")
    assert model["model"] == "secondary"
    assert model["node"]["id"] == "llm"
    assert model["attempts"][0]["error"] == "HTTP 429"
    assert pool.connection.runs[run_id]["status"] == "completed"
    assert emitted[-1][0] == "run.completed"


def test_tool_is_not_replayed_when_following_model_request_fails(monkeypatch):
    from app.model_requests import ModelRequestError

    pool = _Pool()
    _patch_pool(monkeypatch, pool)
    completions, tools = [], []

    async def completion(*args, **kwargs):
        completions.append(True)
        if len(completions) == 2:
            raise ModelRequestError("Model request failed (HTTP 503).", [])
        return {"choices": [{"message": {"tool_calls": [{
            "id": "call_1", "function": {"name": "orders_lookup", "arguments": '{"order_id":"4821"}'},
        }]}}]}

    async def tool(*args, **kwargs):
        tools.append(True)
        return {"found": True}

    async def emit(*args):
        return {}

    monkeypatch.setattr(governed_agent, "_request_completion", completion)
    monkeypatch.setattr(governed_agent, "_invoke_tool", tool)
    with pytest.raises(ModelRequestError):
        asyncio.run(governed_agent._agent_loop(
            "run_test", [], workspace_id="ws", user_id="user", emit=emit,
            set_status=_no_op, finalize=False,
        ))
    assert len(tools) == 1
    assert len(completions) == 2


def test_agent_spec_run_completes_and_streams(monkeypatch) -> None:
    pool = _Pool()
    token, _ = _setup(monkeypatch, pool)

    async def fake_completion(_messages, *, tools=True, **_kwargs):
        assert tools is True
        return {
            "choices": [{"message": {"content": "Order 4821 qualifies."}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3},
        }

    monkeypatch.setattr(governed_agent, "_request_completion", fake_completion)

    with TestClient(app) as client:
        started = client.post(
            "/runs",
            headers=_auth(token),
            json={
                "kind": "agent",
                "input": "Check order 4821.",
                "spec": {
                    "name": "Support triage",
                    "system_prompt": "You are a support agent.",
                    "tools": ["orders.lookup"],
                    "approval": {},
                },
            },
        )
        assert started.status_code == 201
        run_id = started.json()["run_id"]
        for _ in range(100):
            if pool.connection.runs[run_id]["status"] == "completed":
                break
            time.sleep(0.01)

        assert pool.connection.runs[run_id]["status"] == "completed"
        types = [event["type"] for event in _events(pool, run_id)]
        assert "message.delta" in types
        assert types[-1] == "run.completed"


def test_workflow_linear_run_walks_each_node(monkeypatch) -> None:
    pool = _Pool()
    run_id = f"run_{uuid4().hex}"
    workspace_id = str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)

    async def fake_completion(_messages, *, tools=True, **_kwargs):
        assert tools is False
        return {
            "choices": [{"message": {"content": "Summary of the refund."}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 4},
        }

    monkeypatch.setattr(builder, "_request_completion", fake_completion)
    emitted = []

    async def emit(rid, event_type, payload):
        emitted.append((event_type, payload))
        return {}

    async def set_status(rid, status, *, finished=False):
        pool.connection.runs[rid]["status"] = status

    graph = _graph(
        [
            _node("start", "start", "Start"),
            _node("sum", "llm", "Summarize", prompt="Summarize: {{input}}"),
            _node("end", "end", "End"),
        ],
        [_edge("start", "sum"), _edge("sum", "end")],
    )

    asyncio.run(builder.execute_workflow(run_id, "Refund order 4821.", graph, {}, emit, set_status))

    steps = [
        payload
        for event_type, payload in emitted
        if event_type == "workflow.step" and payload["status"] == "entered"
    ]
    assert [step["node_id"] for step in steps] == ["start", "sum", "end"]
    summary = next(
        payload
        for event_type, payload in emitted
        if event_type == "workflow.step" and payload["node_id"] == "sum" and payload["status"] == "completed"
    )
    assert summary["output"] == "Summary of the refund."
    assert emitted[-1][0] == "run.completed"
    assert emitted[-1][1]["output"] == "Summary of the refund."
    assert pool.connection.runs[run_id]["status"] == "completed"


def test_workflow_decision_follows_matching_branch(monkeypatch) -> None:
    pool = _Pool()
    run_id = f"run_{uuid4().hex}"
    workspace_id = str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)

    async def fake_completion(_messages, *, tools=True, **_kwargs):
        return {
            "choices": [{"message": {"content": "The refund is approved."}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    monkeypatch.setattr(builder, "_request_completion", fake_completion)
    emitted = []

    async def emit(rid, event_type, payload):
        emitted.append((event_type, payload))
        return {}

    async def set_status(rid, status, *, finished=False):
        pool.connection.runs[rid]["status"] = status

    graph = _graph(
        [
            _node("start", "start", "Start"),
            _node("ask", "llm", "Draft", prompt="{{input}}"),
            _node("check", "decision", "Approved?", mode="contains", value="approved", trueLabel="  yes  "),
            _node("yes", "end", "Done"),
            _node("no", "end", "Rejected"),
        ],
        [
            _edge("start", "ask"),
            _edge("ask", "check"),
            _edge("check", "yes", "yes"),
            _edge("check", "no", "no"),
        ],
    )

    asyncio.run(builder.execute_workflow(run_id, "Refund 4821.", graph, {}, emit, set_status))

    entered = [
        payload["node_id"]
        for event_type, payload in emitted
        if event_type == "workflow.step" and payload["status"] == "entered"
    ]
    assert "yes" in entered
    assert "no" not in entered
    branches = [
        payload["branch"]
        for event_type, payload in emitted
        if event_type == "workflow.step" and payload.get("branch")
    ]
    assert branches == ["yes"]


def test_workflow_tool_node_pauses_for_approval(monkeypatch) -> None:
    pool = _Pool()
    run_id = f"run_{uuid4().hex}"
    workspace_id = str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)
    emitted = []

    async def emit(rid, event_type, payload):
        emitted.append((event_type, payload))
        return {}

    async def set_status(rid, status, *, finished=False):
        pool.connection.runs[rid]["status"] = status

    graph = _graph(
        [
            _node("start", "start", "Start"),
            _node(
                "refund",
                "tool",
                "Refund",
                tool="orders.refund",
                arguments={"order_id": "4821", "amount": "49.90"},
                approval="ask",
            ),
            _node("end", "end", "End"),
        ],
        [_edge("start", "refund"), _edge("refund", "end")],
    )

    async def scenario():
        task = asyncio.create_task(
            builder.execute_workflow(run_id, "Refund 4821.", graph, {}, emit, set_status)
        )
        for _ in range(200):
            pending = [
                approval
                for approval in pool.connection.approvals.values()
                if approval["run_id"] == run_id
            ]
            if pending:
                break
            await asyncio.sleep(0.01)
        assert pending, "the tool node never requested approval"
        pending[0]["status"] = "approved"
        await task

    asyncio.run(scenario())

    types = [event_type for event_type, _ in emitted]
    assert "approval.required" in types
    assert "tool.completed" in types
    assert emitted[-1][0] == "run.completed", emitted[-1][1]
    assert emitted[-1][1]["steps"] == 3


def test_workflow_step_budget_fails_cleanly(monkeypatch) -> None:
    pool = _Pool()
    run_id = f"run_{uuid4().hex}"
    workspace_id = str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)

    async def fake_completion(_messages, *, tools=True, **_kwargs):
        return {
            "choices": [{"message": {"content": "go again"}}],
            "usage": {},
        }

    monkeypatch.setattr(builder, "_request_completion", fake_completion)
    emitted = []

    async def emit(rid, event_type, payload):
        emitted.append((event_type, payload))
        return {}

    async def set_status(rid, status, *, finished=False):
        pool.connection.runs[rid]["status"] = status

    graph = _graph(
        [
            _node("start", "start", "Start"),
            _node("check", "decision", mode="contains", value="go", trueLabel="loop", falseLabel="done"),
            _node("loop", "llm", "Loop", prompt="{{input}}"),
            _node("end", "end", "End"),
        ],
        [_edge("start", "check"), _edge("check", "loop", "loop"),
         _edge("loop", "check"), _edge("check", "end", "done")],
    )

    asyncio.run(builder.execute_workflow(run_id, "go", graph, {}, emit, set_status))

    assert emitted[-1][0] == "run.failed"
    assert emitted[-1][1]["code"] == "step_limit"
    assert pool.connection.runs[run_id]["status"] == "failed"


def test_invalid_graph_is_rejected_before_a_run_starts(monkeypatch) -> None:
    pool = _Pool()
    token, _ = _setup(monkeypatch, pool)

    with TestClient(app) as client:
        response = client.post(
            "/runs",
            headers=_auth(token),
            json={
                "kind": "workflow",
                "input": "go",
                "graph": {
                    "name": "Broken",
                    "nodes": [
                        _node("a", "start", "Start"),
                        _node("b", "start", "Start 2"),
                        _node("c", "end", "End"),
                    ],
                    "edges": [_edge("a", "c")],
                },
            },
        )
        assert response.status_code == 422
        assert "exactly one Start" in response.json()["detail"]
        assert pool.connection.runs == {}


def test_workflow_agent_node_uses_the_saved_agent(monkeypatch) -> None:
    pool = _Pool()
    run_id = f"run_{uuid4().hex}"
    workspace_id = str(uuid4())
    _seed_run(pool, run_id, workspace_id)
    _patch_pool(monkeypatch, pool)
    seen = {}

    async def fake_completion(messages, *, tools=True, **_kwargs):
        seen["system"] = messages[0]["content"]
        seen["tools"] = tools
        return {
            "choices": [{"message": {"content": "Handled."}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    monkeypatch.setattr(governed_agent, "_request_completion", fake_completion)
    emitted = []

    async def emit(rid, event_type, payload):
        emitted.append((event_type, payload))
        return {}

    async def set_status(rid, status, *, finished=False):
        pool.connection.runs[rid]["status"] = status

    spec = builder.AgentSpec.model_validate(
        {
            "name": "Support triage",
            "system_prompt": "You are the support agent.",
            "tools": ["orders.lookup"],
        }
    )
    graph = _graph(
        [
            _node("start", "start", "Start"),
            _node("agent", "agent", "Triage", agentId="agent_1"),
            _node("end", "end", "End"),
        ],
        [_edge("start", "agent"), _edge("agent", "end")],
    )

    asyncio.run(
        builder.execute_workflow(
            run_id, "Check 4821.", graph, {"agent_1": spec}, emit, set_status
        )
    )

    assert seen["system"] == "You are the support agent."
    assert seen["tools"] is True
    delta = next(payload for event_type, payload in emitted if event_type == "message.delta")
    assert delta["node"] == {"id": "agent", "label": "Triage"}
    assert emitted[-1][0] == "run.completed"


def test_graph_validation_reports_structural_problems() -> None:
    graph = _graph(
        [
            _node("start", "start", "Start"),
            _node("d", "decision", "Check"),
            _node("end", "end", "End"),
        ],
        [_edge("start", "d"), _edge("d", "end")],
    )
    with pytest.raises(ValueError) as exc:
        builder.validate_graph(graph, {})
    assert "Every branch" in str(exc.value)


@pytest.mark.parametrize(("config", "expected"), [
    ({}, "ask"), ({"approval": "ask"}, "ask"), ({"approval": "auto"}, "auto"),
    ({"approval": ""}, None), ({"approval": None}, None), ({"approval": "unexpected"}, None),
    ({"extra": True}, None), ({"arguments": {"order_id": "4821"}}, None),
])
def test_hosted_tool_config_is_explicit_and_prunes_unused_agents(config, expected):
    from app.workflow_source import workflow_source

    graph = _graph(
        [_node("start", "start"), _node("tool", "tool", **{
            "tool": "orders.refund", "arguments": {"order_id": "4821", "amount": "49.90"}, **config,
        }), _node("end", "end")],
        [_edge("start", "tool"), _edge("tool", "end")],
    )
    agents = {"unused": builder.AgentSpec(name="Unused", system_prompt="unreferenced-marker")}
    if expected is None:
        with pytest.raises(ValueError, match="Invalid configuration"):
            builder.normalize_hosted_workflow(graph, agents)
        return
    normalized, referenced = builder.normalize_hosted_workflow(graph, agents)
    assert normalized.nodes[1].config["approval"] == expected
    assert referenced == {}
    assert "unreferenced-marker" not in workflow_source(normalized, referenced)


@pytest.mark.parametrize("mode", ["ask", "auto", "invalid"])
def test_execution_defends_legacy_tool_policy(mode):
    events = []

    async def emit(run_id, kind, payload):
        events.append(kind)

    async def status(*args, **kwargs):
        pass

    async def approve(*args, **kwargs):
        events.append("approval")
        return "approved", None

    coroutine = builder._invoke_tool_node(
        "run", "workspace", "user", "orders.refund", {"order_id": "4821", "amount": "49.90"},
        mode=mode, emit=emit, set_status=status, node={}, local_approval=approve,
    )
    if mode == "invalid":
        with pytest.raises(ValueError, match="approval policy"):
            asyncio.run(coroutine)
        assert not events
    else:
        assert asyncio.run(coroutine)["success"]
        assert ("approval" in events) == (mode == "ask")


@pytest.mark.parametrize(("edges", "error"), [
    ([_edge("start", "branch"), _edge("branch", "end", "yes")], "needs a “no” branch"),
    ([_edge("start", "branch"), _edge("branch", "end", "yes"),
      {**_edge("branch", "end", " YES "), "id": "second"}], "duplicate branch labels"),
    ([_edge("start", "branch"), {**_edge("branch", "end", "default"), "id": "start-branch"}], "Edge ids must be unique"),
    ([_edge("start", "branch"), _edge("start", "end"), _edge("branch", "end", "default")], "exactly one outgoing"),
    ([_edge("start", "branch")], "unreachable from Start"),
])
def test_validation_rejects_ambiguous_or_incomplete_routes(edges, error):
    graph = _graph([_node("start", "start"), _node("branch", "decision", mode="contains"),
                    _node("end", "end")], edges)
    with pytest.raises(ValueError, match=error):
        builder.validate_graph(graph, {})


def test_decision_default_and_always_routes():
    nodes = [_node("start", "start"), _node("branch", "decision", mode="equals"), _node("end", "end")]
    builder.validate_graph(_graph(nodes, [_edge("start", "branch"), _edge("branch", "end", " DEFAULT ")]), {})
    nodes[1] = _node("branch", "decision", mode="always", trueLabel="   ")
    builder.validate_graph(_graph(nodes, [_edge("start", "branch"), _edge("branch", "end", " YES ")]), {})
    nodes[1] = _node("branch", "decision", mode="unknown")
    with pytest.raises(ValueError, match="unknown mode"):
        builder.validate_graph(_graph(nodes, [_edge("start", "branch"), _edge("branch", "end", "default")]), {})
