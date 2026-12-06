"""Builder runs: agent specs and workflow graphs.

Both are executed by the same governed loop as the demo, so approvals,
tool validation, and event attribution never diverge between surfaces.
"""

import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field
from .guardrails import GuardrailBlocked, current_guardrails
from .model_requests import HostedBudgetError, ModelRequestCancelled, ProviderRateLimited, ProviderUnavailable

from .demos.governed_agent import (
    _TOOLS,
    _agent_loop,
    _finish,
    _invoke_tool,
    _load_run_scope,
    _request_completion,
    _tool_id,
    AgentContinuation,
    ApprovalWrites,
    TerminalWriter,
    TimeLimitExceeded,
    ToolRejected,
    validate_tool_arguments,
)

TOOL_IDS = {"orders.lookup", "orders.refund"}
MAX_STEPS = 24
MAX_WORKFLOW_SECONDS = 240
logger = logging.getLogger(__name__)

NodeType = Literal["start", "agent", "llm", "tool", "decision", "end"]


class AgentSpec(BaseModel):
    """An agent built in the playground card."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=240)
    model: str | None = Field(default=None, max_length=120)
    system_prompt: str = Field(min_length=1, max_length=4000)
    tools: list[Literal["orders.lookup", "orders.refund"]] = Field(default_factory=list)
    approval: dict[
        Literal["orders.lookup", "orders.refund"], Literal["ask", "auto"]
    ] = Field(default_factory=dict)


class GraphNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    type: NodeType
    label: str = Field(default="", max_length=80)
    config: dict[str, Any] = Field(default_factory=dict)


class GraphEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=80)
    source: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=40)


class WorkflowGraph(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="Untitled workflow", max_length=80)
    nodes: list[GraphNode] = Field(min_length=1, max_length=40)
    edges: list[GraphEdge] = Field(default_factory=list, max_length=80)


class _NodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _AgentConfig(_NodeConfig):
    agentId: str = Field(min_length=1, max_length=64)
    input: str = Field(default="", max_length=4000)


class _LlmConfig(_NodeConfig):
    prompt: str = Field(min_length=1, max_length=4000)
    model: str | None = Field(default=None, max_length=120)


class _ToolConfig(_NodeConfig):
    tool: Literal["orders.lookup", "orders.refund"]
    arguments: dict[str, Any]
    approval: Literal["ask", "auto"] = "ask"


class _DecisionConfig(_NodeConfig):
    mode: Literal["always", "contains", "equals"] = "always"
    value: str = Field(default="", max_length=400)
    trueLabel: str = Field(default="yes", max_length=40)
    falseLabel: str = Field(default="no", max_length=40)


_HOSTED_CONFIGS = {
    "start": _NodeConfig, "end": _NodeConfig, "agent": _AgentConfig,
    "llm": _LlmConfig, "tool": _ToolConfig, "decision": _DecisionConfig,
}


def validate_hosted_agent(spec: AgentSpec) -> None:
    if len(spec.tools) > len(TOOL_IDS) or len(set(spec.tools)) != len(spec.tools):
        raise ValueError("Agent tools must be distinct.")


def normalize_hosted_workflow(
    graph: WorkflowGraph, agents: dict[str, AgentSpec],
) -> tuple[WorkflowGraph, dict[str, AgentSpec]]:
    if len(agents) > 40 or any(not 1 <= len(key) <= 64 for key in agents):
        raise ValueError("A workflow accepts up to 40 agent specs with IDs of 1 to 64 characters.")
    for spec in agents.values():
        validate_hosted_agent(spec)

    nodes, referenced = [], {}
    for node in graph.nodes:
        try:
            config = _HOSTED_CONFIGS[node.type].model_validate(node.config).model_dump(exclude_unset=True)
            if node.type == "agent" and config["agentId"] in agents:
                referenced[config["agentId"]] = agents[config["agentId"]]
            if node.type == "tool":
                config["approval"] = config.get("approval", "ask")
                config["arguments"] = validate_tool_arguments(config["tool"], config["arguments"])
        except ValueError as exc:
            raise ValueError(f"Invalid configuration for node “{node.label or node.id}”.") from exc
        nodes.append(node.model_copy(update={"config": config}))

    normalized = graph.model_copy(update={"nodes": nodes})
    validate_graph(normalized, referenced)
    return normalized, referenced


class PreparedTool(BaseModel):
    tool: Literal["orders.lookup", "orders.refund"]
    arguments: dict[str, Any]
    risk: Literal["low", "high"]
    node: dict[str, str]
    execution_key: str


class WorkflowContinuation(BaseModel):
    version: Literal[1] = 1
    graph: WorkflowGraph
    agents: dict[str, AgentSpec]
    input: str
    last: str
    node_id: str
    steps: int = Field(ge=1, le=MAX_STEPS)
    tokens_in: int
    tokens_out: int
    elapsed: float = Field(ge=0, allow_inf_nan=False)
    prepared: PreparedTool
    agent: AgentContinuation | None = None
    guardrail_policy: dict | None = None


class _WorkflowPaused(Exception):
    """Leave the graph before a prepared tool without finishing the run."""


def validate_graph(graph: WorkflowGraph, agents: dict[str, AgentSpec]) -> None:
    """Raise ValueError with every structural problem in one message."""
    errors: list[str] = []
    ids = [node.id for node in graph.nodes]
    if len(ids) != len(set(ids)):
        errors.append("Node ids must be unique.")
    known = set(ids)

    starts = [node for node in graph.nodes if node.type == "start"]
    ends = [node for node in graph.nodes if node.type == "end"]
    if len(starts) != 1:
        errors.append("The workflow needs exactly one Start node.")
    if not ends:
        errors.append("The workflow needs at least one End node.")

    edge_ids = [edge.id for edge in graph.edges]
    if len(edge_ids) != len(set(edge_ids)):
        errors.append("Edge ids must be unique.")
    for edge in graph.edges:
        if edge.source not in known:
            errors.append(f"Edge {edge.id} starts at a missing node.")
        if edge.target not in known:
            errors.append(f"Edge {edge.id} points at a missing node.")

    outgoing: dict[str, list[GraphEdge]] = {node_id: [] for node_id in known}
    for edge in graph.edges:
        if edge.source in outgoing:
            outgoing[edge.source].append(edge)

    if starts:
        seen = {starts[0].id}
        queue = [starts[0].id]
        while queue:
            current = queue.pop(0)
            for edge in outgoing.get(current, []):
                if edge.target not in seen and edge.target in known:
                    seen.add(edge.target)
                    queue.append(edge.target)
        for node in graph.nodes:
            if node.id not in seen:
                errors.append(f"Node “{node.label or node.id}” is unreachable from Start.")

    for node in graph.nodes:
        name = node.label or node.id
        branches = outgoing.get(node.id, [])
        if node.type == "end":
            if branches:
                errors.append(f"End node “{name}” cannot have outgoing edges.")
        elif node.type != "decision" and len(branches) != 1:
            errors.append(f"Node “{name}” must have exactly one outgoing edge.")
        if node.type == "decision":
            mode = _decision_mode(node.config)
            labels = [_normalize_branch(edge.label) for edge in branches]
            if mode not in {"always", "contains", "equals"}:
                errors.append(f"Decision “{name}” has an unknown mode.")
            if "" in labels:
                errors.append(f"Every branch out of “{name}” needs a label.")
            if len(labels) != len(set(labels)):
                errors.append(f"Decision “{name}” has duplicate branch labels.")
            if "default" not in labels:
                for matched in (True,) if mode == "always" else (True, False):
                    label = _normalize_branch(_branch_label(node.config, matched))
                    if label not in labels:
                        errors.append(f"Decision “{name}” needs a “{label}” branch or a “default”.")
        if node.type == "agent":
            agent_id = str(node.config.get("agentId") or "")
            if agent_id not in agents:
                errors.append(f"Agent node “{node.label or node.id}” has no agent selected.")
        if node.type == "tool":
            if str(node.config.get("tool") or "") not in TOOL_IDS:
                errors.append(f"Tool node “{node.label or node.id}” has no tool selected.")
        if node.type == "llm" and not str(node.config.get("prompt") or "").strip():
            errors.append(f"LLM node “{node.label or node.id}” needs a prompt.")

    if errors:
        raise ValueError(" ".join(dict.fromkeys(errors)))


def _agent_tool_schemas(spec: AgentSpec) -> list[dict]:
    selected = set(spec.tools)
    return [
        schema
        for schema in _TOOLS
        if _tool_id(schema["function"]["name"]) in selected
    ]


def _spec_policy(spec: AgentSpec):
    def policy(tool: str, risk: str) -> str:
        mode = spec.approval.get(tool)
        if mode is None:
            return "ask" if risk == "high" else "allow"
        return "ask" if mode == "ask" else "allow"

    return policy


def _node_ref(node: GraphNode) -> dict:
    return {"id": node.id, "label": node.label or node.type}


def _node_label(node: GraphNode) -> str:
    return node.label or node.type.capitalize()


async def execute_agent_spec(
    run_id: str,
    task_input: str,
    spec: AgentSpec,
    emit,
    set_status,
    *,
    finish: TerminalWriter | None = None,
    approval_writes: ApprovalWrites | None = None,
) -> None:
    workspace_id, user_id = await _load_run_scope(run_id)
    messages = [
        {"role": "system", "content": spec.system_prompt},
        {"role": "user", "content": task_input},
    ]
    try:
        await _agent_loop(
            run_id,
            messages,
            workspace_id=workspace_id,
            user_id=user_id,
            emit=emit,
            set_status=set_status,
            tool_schemas=_agent_tool_schemas(spec),
            model=spec.model,
            policy_for=_spec_policy(spec),
            finalize=True,
            finish=finish,
            approval_writes=approval_writes,
        )
    except TimeLimitExceeded:
        await _finish(
            run_id,
            "failed",
            {
                "code": "time_limit",
                "message": "The run exceeded its execution time limit.",
            }, emit, set_status, finish,
        )


def _render_template(template: str, state: dict[str, str]) -> str:
    return (
        template.replace("{{input}}", state.get("input", ""))
        .replace("{{last}}", state.get("last", ""))
    )


def _decision_mode(config: dict[str, Any]) -> str:
    mode = config.get("mode")
    return "always" if mode is None else str(mode)


def _normalize_branch(label: str | None) -> str:
    return (label or "").strip().lower()


def _branch_label(config: dict[str, Any], matched: bool) -> str:
    configured = config.get("trueLabel" if matched else "falseLabel")
    return ("" if configured is None else str(configured).strip()) or ("yes" if matched else "no")


def _decision_matches(config: dict[str, Any], last: str) -> bool:
    mode = _decision_mode(config)
    value = str(config.get("value") or "")
    text = last.lower()
    if mode == "always":
        return True
    if mode == "contains":
        return value.lower() in text
    if mode == "equals":
        return text.strip() == value.lower()
    raise ValueError(f"Unknown decision mode “{mode}”.")


async def execute_workflow(
    run_id: str,
    task_input: str,
    graph: WorkflowGraph,
    agents: dict[str, AgentSpec],
    emit,
    set_status,
    *,
    local_approval=None,
    finish: TerminalWriter | None = None,
    pause: Callable[[WorkflowContinuation], Awaitable[None]] | None = None,
    resume: tuple[WorkflowContinuation, dict] | None = None,
) -> None:
    saved, resumed_result = resume if resume is not None else (None, None)
    if saved is not None:
        task_input, graph, agents = saved.input, saved.graph, saved.agents
    validate_graph(graph, agents)
    workspace_id, user_id = (
        await _load_run_scope(run_id) if local_approval is None else ("local", "local")
    )
    outgoing: dict[str, list[GraphEdge]] = {node.id: [] for node in graph.nodes}
    for edge in graph.edges:
        outgoing[edge.source].append(edge)

    start = next(
        node for node in graph.nodes if (node.id == saved.node_id if saved else node.type == "start")
    )
    tokens_in = saved.tokens_in if saved else 0
    tokens_out = saved.tokens_out if saved else 0
    steps = saved.steps if saved else 0
    current: GraphNode | None = start
    started = time.monotonic() - (saved.elapsed if saved else 0)

    def account_model_wait(elapsed: float) -> None:
        nonlocal started
        started += elapsed

    async def approve_locally(*args, **kwargs):
        nonlocal started
        waiting_since = time.monotonic()
        try:
            return await local_approval(*args, **kwargs)
        finally:
            started += time.monotonic() - waiting_since

    approval_adapter = approve_locally if local_approval is not None else None

    async def step_event(node: GraphNode, status: str, **extra: Any) -> None:
        await emit(
            run_id,
            "workflow.step",
            {
                "node_id": node.id,
                "node_label": _node_label(node),
                "node_type": node.type,
                "status": status,
                "step": steps,
                **extra,
            },
        )

    class State(TypedDict):
        input: str
        last: str

    node_names = {node.id: f"step_{index}" for index, node in enumerate(graph.nodes)}

    def bind_node(node: GraphNode):
        async def run_node(state: State) -> Command:
            nonlocal current, steps, tokens_in, tokens_out, saved
            current = node
            if time.monotonic() - started > MAX_WORKFLOW_SECONDS:
                raise TimeLimitExceeded("The workflow exceeded its time limit.")
            continuing, saved = saved, None
            if continuing is None:
                if steps >= MAX_STEPS:
                    raise TimeLimitExceeded("The workflow reached its step limit.")
                steps += 1
                await step_event(node, "entered")
            ref = _node_ref(node)
            output = ""

            async def save_pause(prepared: dict, agent: AgentContinuation | None = None) -> None:
                execution_key = f"{steps}:{agent.tool_calls if agent else 0}"
                guard = current_guardrails()
                await pause(WorkflowContinuation(
                    graph=graph, agents=agents, input=state["input"], last=state["last"],
                    node_id=node.id, steps=steps, tokens_in=tokens_in, tokens_out=tokens_out,
                    elapsed=time.monotonic() - started,
                    prepared=PreparedTool(**prepared, execution_key=execution_key), agent=agent,
                    guardrail_policy=guard.policy.snapshot() if guard else None,
                ))
                raise _WorkflowPaused

            if node.type == "start":
                output = state["input"]

            elif node.type == "agent":
                spec = agents.get(str(node.config.get("agentId") or ""))
                if spec is None:
                    raise ValueError("The agent node has no agent selected.")
                node_input = str(
                    node.config.get("input") or state["last"] or state["input"]
                )
                result = await _agent_loop(
                    run_id,
                    [
                        {"role": "system", "content": spec.system_prompt},
                        {"role": "user", "content": node_input},
                    ],
                    workspace_id=workspace_id,
                    user_id=user_id,
                    emit=emit,
                    set_status=set_status,
                    tool_schemas=_agent_tool_schemas(spec),
                    model=spec.model,
                    policy_for=_spec_policy(spec),
                    node=ref,
                    finalize=False,
                    local_approval=approval_adapter,
                    pause=save_pause if pause else None,
                    resume=(continuing.agent, resumed_result) if continuing else None,
                    account_model_wait=account_model_wait,
                )
                tokens_in += result["tokens_in"]
                tokens_out += result["tokens_out"]
                output = result["text"]

            elif node.type == "llm":
                prompt = _render_template(str(node.config.get("prompt") or ""), state)
                model_started = time.monotonic()
                model = node.config.get("model")
                result = await _request_completion(
                    [{"role": "user", "content": prompt}], tools=False, **({"model": model} if model else {}),
                )
                account_model_wait(time.monotonic() - model_started)
                if result.get("_trace"):
                    await emit(run_id, "model.completed", {**result["_trace"], "node": ref})
                message = result["choices"][0].get("message") or {}
                content = message.get("content")
                if not isinstance(content, str) or not content.strip():
                    raise RuntimeError("The model returned an empty response.")
                usage = result.get("usage") or {}
                tokens_in += int(usage.get("prompt_tokens", 0))
                tokens_out += int(usage.get("completion_tokens", 0))
                output = content
                await emit(run_id, "message.delta", {"text": content, "node": ref})

            elif node.type == "tool":
                if continuing:
                    result = resumed_result
                else:
                    tool = str(node.config.get("tool") or "")
                    arguments = node.config.get("arguments") or {}
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be a JSON object.")
                    arguments = validate_tool_arguments(tool, arguments)
                    mode = node.config.get("approval", "ask")
                    result = await _invoke_tool_node(
                        run_id, workspace_id, user_id, tool, arguments,
                        mode=mode, emit=emit, set_status=set_status, node=ref,
                        local_approval=approval_adapter, pause=save_pause if pause else None,
                    )
                output = json.dumps(result)

            elif node.type == "decision":
                matched = _decision_matches(node.config, state["last"])
                branch = _branch_label(node.config, matched)
                edges = {_normalize_branch(edge.label): edge for edge in outgoing[node.id]}
                chosen = edges.get(_normalize_branch(branch)) or edges["default"]
                await step_event(node, "completed", branch=branch, output=branch)
                return Command(goto=node_names[chosen.target])

            elif node.type == "end":
                output = state["last"] or state["input"]

            await step_event(node, "completed", output=output[:400])
            edges = outgoing.get(node.id, [])
            if node.type == "end":
                destination = END
            else:
                destination = node_names[edges[0].target]
            return Command(update={"last": output}, goto=destination)

        return run_node

    try:
        workflow = StateGraph(State)
        for node in graph.nodes:
            workflow.add_node(node_names[node.id], bind_node(node))
        workflow.add_edge(START, node_names[start.id])
        state = await workflow.compile().ainvoke(
            {"input": task_input, "last": saved.last if saved else ""},
            {"recursion_limit": MAX_STEPS + 2},
        )
    except _WorkflowPaused:
        return
    except GuardrailBlocked as exc:
        await _finish(run_id, "failed", {"code": "guardrail_blocked", "message": str(exc)},
                      emit, set_status, finish)
    except HostedBudgetError as exc:
        await _finish(run_id, "failed", {"code": "hosted_budget", "message": str(exc)},
                      emit, set_status, finish)
    except ProviderRateLimited as exc:
        await _finish(run_id, "failed", exc.public(), emit, set_status, finish)
    except ProviderUnavailable as exc:
        await _finish(run_id, "failed", {"code": "provider_unavailable", "message": str(exc)},
                      emit, set_status, finish)
    except ModelRequestCancelled:
        await _finish(run_id, "cancelled", {
            "message": "The run was cancelled while waiting for the model.",
        }, emit, set_status, finish)
    except ToolRejected as exc:
        final_status = "failed" if exc.decision == "rejected" else "expired"
        await _finish(
            run_id,
            final_status,
            {
                "code": exc.decision,
                "message": "The requested action was not executed.",
            }, emit, set_status, finish,
        )
    except TimeLimitExceeded as exc:
        await _finish(
            run_id,
            "failed",
            {"code": "step_limit", "message": str(exc)}, emit, set_status, finish,
        )
    except Exception as exc:  # surfaced in the trace, never swallowed
        from .model_requests import ModelRequestError

        logger.error("Workflow run failed: %s", run_id)
        await _finish(
            run_id,
            "failed",
            {
                "code": "node_error",
                "message": str(exc) if isinstance(exc, ModelRequestError) else "The workflow node failed.",
                "node": _node_ref(current) if current else None,
                "attempts": exc.attempts if isinstance(exc, ModelRequestError) else [],
            }, emit, set_status, finish,
        )
    else:
        await _finish(
            run_id, "completed", {
                "output": state["last"][:1000],
                "steps": steps,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
            }, emit, set_status, finish,
        )


async def _invoke_tool_node(
    run_id: str,
    workspace_id: str,
    user_id: str,
    tool: str,
    arguments: dict,
    *,
    mode: str,
    emit,
    set_status,
    node: dict,
    local_approval=None,
    pause=None,
) -> dict:
    if mode not in ("ask", "auto"):
        raise ValueError("A tool node approval policy must be 'ask' or 'auto'.")
    risk = "high" if tool == "orders.refund" else "low"
    policy = "ask" if mode == "ask" else "allow"
    return await _invoke_tool(
        run_id,
        workspace_id,
        user_id,
        tool,
        arguments,
        risk=risk,
        policy=policy,
        emit=emit,
        set_status=set_status,
        node=node,
        local_approval=local_approval,
        pause=pause,
    )
