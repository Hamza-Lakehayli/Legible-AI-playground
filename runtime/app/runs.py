"""Persisted run lifecycle and resumable event streams."""

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator
from datetime import date, datetime, time as wall_time, timedelta, timezone
from functools import partial
from typing import Any, Literal
from uuid import UUID, uuid4
from anyio import move_on_after

from asyncpg import Pool
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .auth import validate_scoped_grant, verify_token
from .guardrails import (
    BASELINE, GuardrailBlocked, Guardrails, Policy, current_guardrails, enforcement, free_workflow_text,
)
from langsmith import tracing_context
from .workspace_policy import change_policy, policy_summary, read_policy
from .hosted_budget import reserve_attempt
from .provider_connections import router as provider_router
from .provider_routing import (
    ModelSelection, RunInference, dispatch_targets, funding_authorized, hosted_routes_available,
    inference_binding, pin_selection, playable_binding,
)
from .provider_usage import provider_usage_summary
from .providers import Funding, approved_routes
from .builder import (
    AgentSpec,
    WorkflowContinuation,
    WorkflowGraph,
    execute_agent_spec,
    execute_workflow,
    normalize_hosted_workflow,
    validate_graph,
    validate_hosted_agent,
)
from .config import get_settings
from .db import get_pool
from .demos.governed_agent import (
    ApprovalWrites,
    TerminalWriteError,
    _APPROVAL_TIMEOUT_SECONDS,
    _mock_tool_result,
    _tool_id,
    execute_governed_agent,
)
from .workflow_checkpoints import claim_resume, save_checkpoint
from .model_requests import ModelRequestCancelled, ProviderRateLimited, ProviderUnavailable, inference_targets, model_wait_control

router = APIRouter()
router.include_router(provider_router)
_tasks: set[asyncio.Task[None]] = set()
_TERMINAL = {"completed", "failed", "expired", "cancelled"}
_ADMISSION_LOCK = 0x4C454749424C4501
_LEASE_EXPIRY_SQL = "clock_timestamp() + interval '45 seconds'"
logger = logging.getLogger(__name__)


class StartRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID | None = None
    funding_mode: Funding | None = None
    model_selection: ModelSelection | None = None

    input: str = Field(min_length=1, max_length=5000)
    kind: Literal["agent", "workflow"] = "agent"
    spec: AgentSpec | None = None
    graph: WorkflowGraph | None = None
    agents: dict[str, AgentSpec] = Field(default_factory=dict)


class ApprovalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "edited", "rejected"]
    arguments: dict[str, Any] | None = None


def _body_schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def inline(value):
        if isinstance(value, dict):
            if "$ref" in value:
                return inline(definitions[value["$ref"].removeprefix("#/$defs/")])
            return {key: inline(item) for key, item in value.items()}
        if isinstance(value, list):
            return [inline(item) for item in value]
        return value

    return {"requestBody": {"required": True, "content": {"application/json": {"schema": inline(schema)}}}}


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Expected a finite JSON number")
    return number


async def _read_bounded_json(request: Request, limit: int) -> Any:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise HTTPException(413, "request body too large")
        except ValueError:
            pass
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(413, "request body too large")
        raw.extend(chunk)
    # PostgreSQL text and JSONB reject escaped NULs and unpaired surrogates.
    return json.loads(raw.decode("utf-8"), parse_float=_finite_float, parse_constant=_finite_float,
                      object_pairs_hook=_json_object)


_INVALID_JSON_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def _json_object(pairs: list[tuple[str, Any]]) -> dict:
    def check(value: Any) -> None:
        if isinstance(value, str) and _INVALID_JSON_TEXT.search(value):
            raise ValueError("Invalid character in JSON string")
        if isinstance(value, list):
            for item in value:
                check(item)

    for key, value in pairs:
        check(key)
        check(value)
    return dict(pairs)


async def _require_pool() -> Pool:
    pool = await get_pool()
    if pool is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Runtime database is not configured",
        )
    return pool


def _claims_from_request(
    request: Request, expected_demo: str | None = None, *, purpose: str = "run",
) -> dict:
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    claims = verify_token(
        authorization.removeprefix("Bearer ").strip(),
        get_settings().runtime_token_public_key,
    )
    if (
        not isinstance(claims.get("sub"), str)
        or not isinstance(claims.get("ws"), str)
        or not isinstance(claims.get("demo"), str)
        or not claims.get("jti")
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token claims")
    if expected_demo and claims["demo"] != expected_demo:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "token is not valid for this demo")
    if claims["demo"] != "governed-agent":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "unsupported demo")
    if claims.get("purpose", "run") != purpose:
        raise HTTPException(403, "credential is not authorized for this operation")
    if purpose != "run":
        validate_scoped_grant(claims)
    return claims


FREE_RUNS_PER_WEEK = 10
PRO_RUNS_PER_DAY = 60


def _run_quota(claims: dict) -> tuple[Literal["week", "day"], int]:
    plan = claims.get("plan", "free")
    error = HTTPException(status.HTTP_403_FORBIDDEN, "invalid run limits")
    if "limits" not in claims:
        if plan == "free":
            return "week", FREE_RUNS_PER_WEEK
        raise error
    limits = claims["limits"]
    if not isinstance(limits, dict):
        raise error
    if plan == "pro" and "runs_per_week" not in limits:
        value = limits.get("runs_per_day")
        if type(value) is int and value == PRO_RUNS_PER_DAY:
            return "day", value
    if plan == "free":
        if "runs_per_week" in limits:
            value = limits["runs_per_week"]
            if "runs_per_day" not in limits and type(value) is int and value == FREE_RUNS_PER_WEEK:
                return "week", value
        else:
            # Retire the daily Free allowance without waiting for old tokens to expire.
            value = limits.get("runs_per_day")
            if type(value) is int and 1 <= value <= 15:
                return "week", min(value, FREE_RUNS_PER_WEEK)
    raise error


def _usage_window(now: datetime, period: Literal["week", "day"]) -> tuple[date, date, datetime]:
    today = now.astimezone(timezone.utc).date()
    if period == "week":
        first = today - timedelta(days=today.weekday())
        reset = first + timedelta(days=7)
    else:
        first = today
        reset = today + timedelta(days=1)
    return today, first, datetime.combine(reset, wall_time(), timezone.utc)


async def _insert_event(conn: Any, run_id: str, event_type: str, payload: dict) -> dict:
    exists = await conn.fetchval(
        "SELECT id FROM runtime.runs WHERE id = $1 FOR UPDATE",
        run_id,
    )
    if exists is None:
        raise RuntimeError(f"Cannot append an event to missing run {run_id}")
    seq = await conn.fetchval(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM runtime.run_events WHERE run_id = $1",
        run_id,
    )
    row = await conn.fetchrow(
        """INSERT INTO runtime.run_events (run_id, seq, type, payload)
           VALUES ($1, $2, $3, $4::jsonb)
           RETURNING created_at""",
        run_id,
        seq,
        event_type,
        json.dumps(payload),
    )
    return {
        "run_id": run_id,
        "seq": seq,
        "type": event_type,
        "payload": payload,
        "ts": row["created_at"].timestamp(),
    }


class WorkerLeaseLost(Exception):
    """This worker no longer owns writes for the run."""


async def _lock_owned_run(conn: Any, run_id: str, owner: UUID) -> None:
    await conn.fetchval("SELECT id FROM runtime.runs WHERE id = $1 FOR UPDATE", run_id)
    if not await conn.fetchval(
        """SELECT worker_id = $2 AND lease_until > clock_timestamp()
                  AND status IN ('queued', 'running', 'waiting')
           FROM runtime.runs WHERE id = $1""",
        run_id, owner,
    ):
        raise WorkerLeaseLost(run_id)


async def _emit(run_id: str, event_type: str, payload: dict, *, owner: UUID | None = None) -> dict:
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            if owner is not None:
                await _lock_owned_run(conn, run_id, owner)
            await _write_findings(conn, run_id)
            return await _insert_event(conn, run_id, event_type, payload)


async def _write_findings(conn, run_id, guardrails=None):
    guardrails = guardrails or current_guardrails()
    if guardrails:
        for finding in guardrails.drain():
            await _insert_event(conn, run_id, "guardrail.applied", finding)


async def _reserve_admission(
    conn: Any, workspace_id: str, quota: tuple[Literal["week", "day"], int],
    capacity: int, workspace_capacity: int, *, mode: Funding = "hosted_free",
) -> None:
    # Admission serializes the period read and daily ledger increment.
    period, limit = quota
    now = await conn.fetchval("SELECT clock_timestamp()")
    today, first, reset = _usage_window(now, period)
    ledger = "byok_usage_daily" if mode == "byok" else "usage_daily"
    used = await conn.fetchval(
        f"""SELECT coalesce(sum(runs), 0) FROM runtime.{ledger}
            WHERE workspace_id=$1::uuid AND day BETWEEN $2 AND $3""",
        workspace_id, first, today,
    )
    if used >= limit:
        retry_after = max(1, math.ceil((reset - now).total_seconds()))
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, {
            "code": "byok_platform_quota_exhausted" if mode == "byok" else "run_quota",
            "period": period, "limit": limit, "resets_at": reset.isoformat(),
        }, headers={"Retry-After": str(retry_after)})
    await conn.execute(
        f"""INSERT INTO runtime.{ledger} (workspace_id, day, runs)
           VALUES ($1::uuid, $2, 1)
           ON CONFLICT (workspace_id, day) DO UPDATE SET runs = {ledger}.runs + 1""",
        workspace_id, today,
    )
    active = await conn.fetchval(
        "SELECT count(*) FROM runtime.runs WHERE status IN ('queued', 'running', 'waiting')"
    )
    workspace_active = await conn.fetchval(
        """SELECT count(*) FROM runtime.runs WHERE status IN ('queued', 'running', 'waiting')
           AND workspace_id = $1::uuid""",
        workspace_id,
    )
    if active >= capacity or workspace_active >= min(workspace_capacity, capacity):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            {"code": "run_capacity", "message": "Runtime is at capacity. Try again shortly."},
            headers={"Retry-After": "5"},
        )


async def _set_status(run_id: str, run_status: str, *, owner: UUID) -> None:
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _lock_owned_run(conn, run_id, owner)
            await conn.execute("UPDATE runtime.runs SET status = $2 WHERE id = $1", run_id, run_status)


async def _finish_locked(conn: Any, run_id: str, outcome: str, payload: dict) -> None:
    await _write_findings(conn, run_id)
    mode = await conn.fetchval("SELECT inference->>'mode' FROM runtime.runs WHERE id=$1", run_id)
    if mode in ("hosted_free", "byok"):
        summary = await provider_usage_summary(conn, run_id, mode, completed=outcome == "completed")
        await conn.execute("UPDATE runtime.runs SET provider_usage_summary=$2::jsonb WHERE id=$1",
                           run_id, json.dumps(summary))
        payload = {**payload, "provider_usage_summary": summary}
        for field, dimension in (("tokens_in", "input"), ("tokens_out", "output")):
            count = summary[dimension]["known_tokens"]
            if count is None or count >= 2**31:
                payload.pop(field, None)
            else:
                payload[field] = count
    await _insert_event(conn, run_id, f"run.{outcome}", payload)
    await conn.execute(
        """UPDATE runtime.runs SET status = $2, ended_at = now(),
                  tokens_in = coalesce($3::integer, tokens_in),
                  tokens_out = coalesce($4::integer, tokens_out),
                  worker_id = NULL, lease_until = NULL
           WHERE id = $1""",
        run_id, outcome, payload.get("tokens_in"), payload.get("tokens_out"),
    )


async def finish_run(run_id: str, outcome: str, payload: dict, *, owner: UUID | None = None) -> None:
    try:
        pool = await _require_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                current = await conn.fetchval(
                    "SELECT status FROM runtime.runs WHERE id = $1 FOR UPDATE", run_id,
                )
                if current is None or current in _TERMINAL:
                    return
                if owner is not None:
                    await _lock_owned_run(conn, run_id, owner)
                await _finish_locked(conn, run_id, outcome, payload)
    except WorkerLeaseLost:
        raise
    except Exception as exc:
        raise TerminalWriteError(f"Could not record terminal outcome for {run_id}") from exc


async def _fail_interrupted_locked(conn: Any, run_id: str, *, invalid: bool = False) -> None:
    await conn.execute(
        "UPDATE runtime.approvals SET status = 'expired' WHERE run_id = $1 AND status = 'pending'",
        run_id,
    )
    await _finish_locked(conn, run_id, "failed", {
        "code": "invalid_checkpoint" if invalid else "runtime_restarted",
        "message": "The saved workflow could not be restored." if invalid else
                   "The runtime restarted before this run completed.",
    })


async def recover_interrupted_runs(*, include_pending: bool = True) -> None:
    """Reconcile durable waits and fail interrupted work that cannot be resumed."""
    pool = await get_pool()
    if pool is None:
        return
    cursor = ""
    while True:
        async with pool.acquire() as conn:
            candidates = await conn.fetch(
                """SELECT r.id FROM runtime.runs r
                   WHERE r.id > $1 AND r.status IN ('queued', 'running', 'waiting')
                     AND (r.worker_id IS NULL OR r.lease_until IS NULL OR r.lease_until <= clock_timestamp())
                     AND ($2 OR r.status <> 'waiting' OR r.worker_id IS NOT NULL OR NOT EXISTS (
                         SELECT 1 FROM runtime.workflow_checkpoints c JOIN runtime.approvals a
                             ON a.id = c.approval_id AND a.run_id = c.run_id
                         WHERE c.run_id = r.id AND c.version = 1 AND c.claimed_at IS NULL
                           AND a.status = 'pending' AND a.expires_at > clock_timestamp()
                     ))
                   ORDER BY r.id LIMIT 32""",
                cursor, include_pending,
            )
        if not candidates:
            return
        for row in candidates:
            try:
                await _dispatch_workflow_resume(row["id"], reconcile=True)
            except Exception:
                logger.exception("Could not reconcile run: %s", row["id"])
        cursor = candidates[-1]["id"]
        if len(candidates) < 32:
            return


async def reconcile_runs_periodically() -> None:
    while True:
        await asyncio.sleep(5)
        try:
            await recover_interrupted_runs(include_pending=False)
        except Exception:
            logger.exception("Could not scan for interrupted runs")


def _failure_payload(exc: Exception) -> dict:
    from .model_requests import HostedBudgetError, ModelRequestError

    if isinstance(exc, GuardrailBlocked):
        return {"code": "guardrail_blocked", "message": str(exc)}
    if isinstance(exc, HostedBudgetError):
        return {"code": "hosted_budget", "message": str(exc)}
    if isinstance(exc, ProviderRateLimited):
        return exc.public()
    if isinstance(exc, ProviderUnavailable):
        return {"code": "provider_unavailable", "message": str(exc)}
    if isinstance(exc, ModelRequestError):
        return {"code": "model_error", "message": str(exc), "attempts": exc.attempts}
    return {"code": "runtime_error", "message": "The run could not be completed."}


async def _renew_lease(run_id: str, owner: UUID) -> None:
    pool = await _require_pool()
    while True:
        await asyncio.sleep(10)
        async with pool.acquire() as conn:
            async with conn.transaction():
                try:
                    await _lock_owned_run(conn, run_id, owner)
                except WorkerLeaseLost:
                    return
                await conn.execute(
                    f"UPDATE runtime.runs SET lease_until = {_LEASE_EXPIRY_SQL} WHERE id = $1", run_id,
                )


async def _with_lease(worker, run_id: str, body, owner: UUID, policy: Policy, binding=None) -> None:
    from .model_requests import reserve_hosted_attempt

    async def reserve(model, max_tokens):
        if not getattr(get_settings(), "legacy_inference_enabled", False):
            raise ProviderUnavailable("Legacy inference is disabled. Start a new run with an approved model.")
        return await reserve_attempt(await _require_pool(), get_settings(), run_id, owner, model, max_tokens)

    heartbeat = asyncio.create_task(_renew_lease(run_id, owner))
    token = model_wait_control.set(partial(_control_model_wait, run_id, owner))
    budget_token = reserve_hosted_attempt.set(reserve)
    binding_token = inference_binding.set(binding)
    route_token = inference_targets.set(()) if binding else None
    try:
        if binding:
            inference_targets.set(dispatch_targets(await _require_pool(), run_id, owner, binding))
        with enforcement(Guardrails(policy)), tracing_context(enabled=False):
            await worker(run_id, body, owner=owner)
    finally:
        if route_token is not None:
            inference_targets.reset(route_token)
        inference_binding.reset(binding_token)
        reserve_hosted_attempt.reset(budget_token)
        model_wait_control.reset(token)
        heartbeat.cancel()
        result, = await asyncio.gather(heartbeat, return_exceptions=True)
        if isinstance(result, Exception):
            logger.error("Lease renewal stopped for run: %s", run_id, exc_info=result)


def _worker_callbacks(owner: UUID):
    return partial(_emit, owner=owner), partial(_set_status, owner=owner), partial(finish_run, owner=owner)


async def _model_wait_state(conn, run_id: str, request_id: str) -> str | None:
    return await conn.fetchval(
        """SELECT payload->>'action' FROM runtime.run_events
           WHERE run_id = $1 AND type IN ('model.waiting', 'model.wait_decision', 'model.wait_closed')
             AND payload->>'request_id' = $2 ORDER BY seq DESC LIMIT 1""",
        run_id, request_id,
    )


async def _control_model_wait(run_id: str, owner: UUID, request_id: str, operation: str) -> str | None:
    pool = await _require_pool()
    async with pool.acquire() as conn:
        if operation == "status":
            return await _model_wait_state(conn, run_id, request_id)
        async with conn.transaction():
            await _lock_owned_run(conn, run_id, owner)
            if operation == "prompt":
                await _insert_event(conn, run_id, "model.waiting", {"request_id": request_id, "action": "pending"})
                return "pending"
            action = await _model_wait_state(conn, run_id, request_id)
            if operation != "expire" or action != "keep":
                await _insert_event(conn, run_id, "model.wait_closed", {"request_id": request_id, "action": "closed"})
            return action


@router.post("/runs/{run_id}/model-waits/{request_id}/{action}")
async def decide_model_wait(run_id: str, request_id: UUID, action: Literal["keep", "cancel"], request: Request) -> dict:
    claims = _claims_from_request(request)
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            run = await conn.fetchrow(
                """SELECT status FROM runtime.runs WHERE id = $1
                   AND workspace_id = $2::uuid AND user_id = $3::uuid FOR UPDATE""",
                run_id, claims["ws"], claims["sub"],
            )
            if run is None:
                raise HTTPException(404, "run not found")
            current = await _model_wait_state(conn, run_id, request_id.hex)
            if run["status"] != "running" or current not in {"pending", "keep", "cancel"}:
                raise HTTPException(409, "The model is no longer waiting for a decision.")
            if current != action:
                if current == "cancel":
                    raise HTTPException(409, "Cancellation is already in progress.")
                await _insert_event(conn, run_id, "model.wait_decision", {"request_id": request_id.hex, "action": action})
    return {"action": action}


async def _create_approval_locked(conn: Any, run_id: str, workspace_id: str, payload: dict):
    expires_at = await conn.fetchval(
        """INSERT INTO runtime.approvals
               (id, run_id, workspace_id, tool, arguments, risk, status, expires_at)
           VALUES ($1, $2, $3::uuid, $4, $5::jsonb, $6, 'pending',
                   clock_timestamp() + $7 * interval '1 second')
           RETURNING expires_at""",
        payload["approval_id"], run_id, workspace_id, payload["tool"],
        json.dumps(payload["arguments"]), payload["risk"], payload["expires_in"],
    )
    await _insert_event(conn, run_id, "approval.required", payload)
    return expires_at


async def _create_legacy_approval(run_id: str, workspace_id: str, payload: dict, *, owner: UUID) -> None:
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _lock_owned_run(conn, run_id, owner)
            await _create_approval_locked(conn, run_id, workspace_id, payload)
            await conn.execute("UPDATE runtime.runs SET status = $2 WHERE id = $1", run_id, "waiting")


async def _expire_legacy_approval(run_id: str, approval_id: str, *, owner: UUID) -> bool:
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _lock_owned_run(conn, run_id, owner)
            return bool(await conn.fetchval(
                """UPDATE runtime.approvals SET status = 'expired'
                   WHERE id = $1 AND run_id = $2 AND status = 'pending' RETURNING id""",
                approval_id, run_id,
            ))


def _approval_writes(owner: UUID) -> ApprovalWrites:
    return ApprovalWrites(partial(_create_legacy_approval, owner=owner), partial(_expire_legacy_approval, owner=owner))


async def _pause_workflow(run_id: str, snapshot: WorkflowContinuation, *, owner: UUID) -> None:
    approval_id = f"approval_{uuid4().hex}"
    prepared = snapshot.prepared
    payload = {
        "approval_id": approval_id, "tool": prepared.tool, "arguments": prepared.arguments,
        "risk": prepared.risk, "node": prepared.node, "expires_in": _APPROVAL_TIMEOUT_SECONDS,
        "reason": "This action requires a human decision.",
    }
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _lock_owned_run(conn, run_id, owner)
            workspace = await conn.fetchval("SELECT workspace_id FROM runtime.runs WHERE id = $1", run_id)
            await _write_findings(conn, run_id)
            expires_at = await _create_approval_locked(conn, run_id, str(workspace), payload)
            if not await save_checkpoint(conn, run_id, approval_id, expires_at, snapshot.model_dump(mode="json")):
                raise RuntimeError("Could not save workflow approval checkpoint")
            await conn.execute(
                "UPDATE runtime.runs SET status = 'waiting', worker_id = NULL, lease_until = NULL WHERE id = $1",
                run_id,
            )


class InvalidWorkflowCheckpoint(ValueError):
    """A saved boundary cannot safely be resumed."""


def _load_continuation(row: Any) -> WorkflowContinuation:
    try:
        data = json.loads(row["snapshot"])
        if row["version"] != 1 or not isinstance(data, dict) or type(data.get("version")) is not int:
            raise ValueError("Unsupported checkpoint version")
        snapshot = WorkflowContinuation.model_validate(data)
        validate_graph(snapshot.graph, snapshot.agents)
        node = next(node for node in snapshot.graph.nodes if node.id == snapshot.node_id)
        prepared, agent = snapshot.prepared, snapshot.agent
        if prepared.node.get("id") != node.id or prepared.tool != row["tool"]:
            raise ValueError("Prepared call does not match the saved approval")
        validate_tool_arguments(prepared.tool, prepared.arguments)
        if node.type == "agent" and agent is not None:
            spec = snapshot.agents[str(node.config["agentId"])]
            call = agent.calls[agent.next_index - 1]
            if (
                call["id"] != agent.call_id or _tool_id(call["function"]["name"]) != prepared.tool
                or prepared.tool not in spec.tools
            ):
                raise ValueError("Invalid saved agent call")
        elif node.type != "tool" or agent is not None or node.config.get("tool") != prepared.tool:
            raise ValueError("Invalid saved tool node")
        if prepared.execution_key != f"{snapshot.steps}:{agent.tool_calls if agent else 0}":
            raise ValueError("Invalid execution key")
        return snapshot
    except (TypeError, KeyError, IndexError, StopIteration, ValueError) as exc:
        raise InvalidWorkflowCheckpoint("Workflow checkpoint could not be restored") from exc


async def _lock_workflow_wait(conn: Any, run_id: str, reconcile: bool):
    run = await conn.fetchrow("SELECT status, worker_id, guardrail_policy FROM runtime.runs WHERE id = $1 FOR UPDATE", run_id)
    if not run or run["status"] in _TERMINAL:
        return None
    if run["status"] != "waiting" or run["worker_id"] is not None:
        if reconcile:
            live = await conn.fetchval(
                "SELECT worker_id IS NOT NULL AND lease_until > clock_timestamp() FROM runtime.runs WHERE id = $1",
                run_id,
            )
            if not live:
                await _fail_interrupted_locked(conn, run_id)
        return None

    row = await conn.fetchrow(
        """SELECT c.snapshot, c.version, c.claimed_at, a.id, a.tool, a.status, a.arguments,
                  a.expires_at <= clock_timestamp() AS due
           FROM runtime.workflow_checkpoints c JOIN runtime.approvals a
             ON a.id = c.approval_id AND a.run_id = c.run_id
           WHERE c.run_id = $1 FOR UPDATE OF a""",
        run_id,
    )
    if row is None:
        if reconcile:
            await _fail_interrupted_locked(conn, run_id)
        return None
    try:
        if row["claimed_at"] is not None:
            raise InvalidWorkflowCheckpoint("Checkpoint has already been consumed")
        snapshot = _load_continuation(row)
        pinned = run["guardrail_policy"]
        try:
            saved_policy = Policy(**snapshot.guardrail_policy) if snapshot.guardrail_policy is not None else None
            run_policy = Policy(**json.loads(pinned)) if pinned is not None else None
            if run_policy != saved_policy:
                raise ValueError
        except (ValueError, TypeError):
            raise InvalidWorkflowCheckpoint("Checkpoint policy does not match the run") from None
        approval_status = row["status"]
        arguments = None
        if approval_status in {"edited", "approved"}:
            try:
                arguments = validate_tool_arguments(snapshot.prepared.tool, json.loads(row["arguments"]))
                Guardrails(Policy(**snapshot.guardrail_policy) if snapshot.guardrail_policy else BASELINE).scan(
                    arguments, "approval",
                )
            except (ValueError, TypeError) as exc:
                raise InvalidWorkflowCheckpoint("Invalid saved approval arguments") from exc
        elif approval_status not in {"rejected", "expired", "pending"}:
            raise InvalidWorkflowCheckpoint("Unknown approval decision")
    except InvalidWorkflowCheckpoint:
        if not reconcile:
            raise
        await _fail_interrupted_locked(conn, run_id, invalid=True)
        return None

    if approval_status == "pending":
        if not reconcile or not row["due"]:
            return None
        await conn.execute(
            "UPDATE runtime.approvals SET status = 'expired' WHERE id = $1", row["id"],
        )
    return row["id"], snapshot, arguments


async def _claim_workflow_resume(run_id: str, *, reconcile: bool = False):
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            wait = await _lock_workflow_wait(conn, run_id, reconcile)
            if wait is None:
                return None
            approval_id, snapshot, arguments = wait
            approval = await claim_resume(conn, run_id, approval_id)
            if approval is None:
                return None
            decision = approval["decision"]
            prepared = snapshot.prepared
            resolution = {
                "approval_id": approval["approval_id"], "decision": decision, "node": prepared.node,
                "arguments": json.loads(approval["arguments"]) if decision == "edited" else None,
                "decided_by": str(approval["decided_by"]) if approval["decided_by"] else None,
            }
            if decision in {"rejected", "expired"}:
                await _insert_event(conn, run_id, "approval.resolved", resolution)
                outcome = "failed" if decision == "rejected" else "expired"
                await _finish_locked(conn, run_id, outcome, {
                    "code": decision, "message": "The requested action was not executed.",
                })
                return None

            existing = await conn.fetchval(
                """SELECT result FROM runtime.workflow_tool_executions
                   WHERE run_id = $1 AND execution_key = $2""",
                run_id, prepared.execution_key,
            )
            if existing is None:
                guard = Guardrails(Policy(**snapshot.guardrail_policy) if snapshot.guardrail_policy else BASELINE)
                try:
                    result = guard.scan(_mock_tool_result(prepared.tool, arguments), "tool_output",
                                        free_text=lambda path: path in (("note",), ("message",)))
                except GuardrailBlocked as exc:
                    await _insert_event(conn, run_id, "approval.resolved", resolution)
                    await _write_findings(conn, run_id, guard)
                    await _finish_locked(conn, run_id, "failed", _failure_payload(exc))
                    return None
                await _write_findings(conn, run_id, guard)
                await conn.execute(
                    """INSERT INTO runtime.workflow_tool_executions (run_id, execution_key, result)
                       VALUES ($1, $2, $3::jsonb)""",
                    run_id, prepared.execution_key, json.dumps(result),
                )
                await _insert_event(conn, run_id, "approval.resolved", resolution)
                await _insert_event(conn, run_id, "tool.completed", {
                    "tool": prepared.tool, "result": result, "node": prepared.node,
                })
            else:
                result = json.loads(existing)

            owner = uuid4()
            await conn.execute(
                f"""UPDATE runtime.runs SET status = 'running', worker_id = $2,
                       lease_until = {_LEASE_EXPIRY_SQL} WHERE id = $1""",
                run_id, owner,
            )
            return owner, snapshot, result


def _schedule_worker(worker, run_id: str, body, owner: UUID, policy: Policy = BASELINE, binding=None) -> None:
    task = asyncio.create_task(_with_lease(worker, run_id, body, owner, policy, binding))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _dispatch_workflow_resume(run_id: str, *, reconcile: bool = False) -> None:
    claimed = await _claim_workflow_resume(run_id, reconcile=reconcile)
    if claimed is None:
        return
    owner, snapshot, result = claimed
    body = StartRunBody(kind="workflow", input=snapshot.input, graph=snapshot.graph, agents=snapshot.agents)
    policy = Policy(**snapshot.guardrail_policy) if snapshot.guardrail_policy else BASELINE
    async with (await _require_pool()).acquire() as conn:
        saved = await conn.fetchval("SELECT inference FROM runtime.runs WHERE id=$1", run_id)
    try:
        binding = RunInference.model_validate_json(saved) if saved is not None else None
    except ValueError:
        await finish_run(run_id, "failed", {"code": "provider_unavailable", "message": "The run's pinned model route is invalid."},
                         owner=owner)
        return
    _schedule_worker(partial(_run_builder_worker, resume=(snapshot, result)), run_id, body, owner, policy, binding)


async def _run_worker(run_id: str, task_input: str, *, owner: UUID) -> None:
    emit, set_status, finish = _worker_callbacks(owner)
    try:
        await set_status(run_id, "running")
        await execute_governed_agent(
            run_id, task_input, emit, set_status, finish=finish, approval_writes=_approval_writes(owner),
        )
    except asyncio.CancelledError:
        raise
    except ModelRequestCancelled:
        await finish(run_id, "cancelled", {"message": "The run was cancelled while waiting for the model."})
    except WorkerLeaseLost:
        return
    except TerminalWriteError:
        logger.exception("Could not persist outcome for run: %s", run_id)
    except Exception as exc:
        logger.error("Governed-agent run failed: %s", run_id)
        try:
            await finish(run_id, "failed", _failure_payload(exc))
        except WorkerLeaseLost:
            return
        except Exception:
            logger.exception("Could not persist failure for run: %s", run_id)


async def _run_builder_worker(
    run_id: str, body: StartRunBody, *, owner: UUID,
    resume: tuple[WorkflowContinuation, dict] | None = None,
) -> None:
    emit, set_status, finish = _worker_callbacks(owner)
    try:
        await set_status(run_id, "running")
        if body.kind == "workflow":
            from .workflow_source import workflow_source

            assert body.graph is not None
            if resume is None:
                guard = current_guardrails()
                await emit(run_id, "workflow.source", {
                    "python": workflow_source(body.graph, body.agents, policy=guard.policy if guard else BASELINE,
                                              inference=inference_binding.get()),
                })
            await execute_workflow(
                run_id,
                body.input,
                body.graph,
                body.agents,
                emit,
                set_status,
                finish=finish,
                pause=partial(_pause_workflow, run_id, owner=owner),
                resume=resume,
            )
        else:
            assert body.spec is not None
            await execute_agent_spec(
                run_id, body.input, body.spec, emit, set_status, finish=finish,
                approval_writes=_approval_writes(owner),
            )
    except asyncio.CancelledError:
        raise
    except ModelRequestCancelled:
        await finish(run_id, "cancelled", {"message": "The run was cancelled while waiting for the model."})
    except WorkerLeaseLost:
        return
    except TerminalWriteError:
        logger.exception("Could not persist outcome for run: %s", run_id)
    except Exception as exc:
        logger.error("Builder run failed: %s", run_id)
        try:
            await finish(run_id, "failed", _failure_payload(exc))
        except WorkerLeaseLost:
            return
        except Exception:
            logger.exception("Could not persist failure for run: %s", run_id)


@router.post("/runs", status_code=status.HTTP_201_CREATED, openapi_extra=_body_schema(StartRunBody))
async def start_run(request: Request) -> dict:
    claims = _claims_from_request(request, expected_demo="governed-agent")
    hosted_quota = _run_quota(claims)
    try:
        body = StartRunBody.model_validate(await _read_bounded_json(request, 512 * 1024))
    except (ValueError, RecursionError) as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "input must be a JSON object with a non-empty input (maximum 5000 characters)",
        ) from None

    pool = await _require_pool()
    run_id = f"run_{uuid4().hex}"
    owner = uuid4()
    settings = get_settings()
    mode = body.funding_mode or "hosted_free"
    quota = ("day", settings.byok_daily_limit) if mode == "byok" else hosted_quota
    digest = None
    if body.request_id is not None:
        # Keep the legacy digest unchanged for in-flight clients during cutover.
        omitted = {"request_id"}
        if body.funding_mode is None and body.model_selection is None:
            omitted |= {"funding_mode", "model_selection"}
        payload = body.model_dump(mode="json", exclude=omitted)
        if body.model_selection is not None:
            # Preserve historical digests for the admission-only confirmation fields.
            for field in ("connection_generation", "consent_revisions"):
                if payload["model_selection"][field] is None:
                    payload["model_selection"].pop(field)
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", _ADMISSION_LOCK)
            if body.request_id is not None:
                existing = await conn.fetchrow(
                    """SELECT id, status, request_digest FROM runtime.runs
                       WHERE workspace_id = $1::uuid AND user_id = $2::uuid AND request_id = $3""",
                    claims["ws"], claims["sub"], body.request_id,
                )
                if existing:
                    if existing["request_digest"] != digest:
                        raise HTTPException(409, "Request ID already belongs to a different run request")
                    return {"run_id": existing["id"], "status": existing["status"]}
            if not funding_authorized(claims, mode):
                raise HTTPException(403, "This grant does not authorize the selected funding mode.")
            admission_query = ("SELECT accepting FROM runtime.admission_control" if mode == "byok"
                               else "SELECT accepting AND billing_safe FROM runtime.admission_control")
            if await conn.fetchval(admission_query) is not True:
                raise HTTPException(503, {"code": "admissions_paused", "message": "New runs are temporarily paused."},
                                    headers={"Retry-After": "60"})
            policy = await read_policy(conn, claims["ws"])
            guard = Guardrails(policy)
            try:
                data = body.model_dump(mode="json", exclude={"request_id", "funding_mode", "model_selection"})
                body = StartRunBody.model_validate({
                    **guard.scan(data, "admission", free_text=free_workflow_text),
                    "request_id": body.request_id,
                    "funding_mode": body.funding_mode,
                    "model_selection": body.model_selection,
                })
                if body.spec is not None:
                    validate_hosted_agent(body.spec)
                if body.kind == "workflow":
                    if body.graph is None:
                        raise ValueError("a workflow run needs a graph")
                    body.graph, body.agents = normalize_hosted_workflow(body.graph, body.agents)
            except GuardrailBlocked as exc:
                raise HTTPException(422, {"code": "guardrail_blocked", "category": exc.category,
                                          "message": str(exc)}) from None
            except ValidationError:
                raise HTTPException(422, "Workflow fields are invalid after safety checks.") from None
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            binding = None
            if body.funding_mode or body.model_selection or approved_routes(settings, "hosted_free"):
                if body.model_selection is not None and body.funding_mode is None:
                    raise HTTPException(422, "Choose an explicit funding mode for the selected model.")
                try:
                    specs = [body.spec] if body.spec else list(body.agents.values())
                    tools = (any(spec.tools for spec in specs) if body.graph or body.spec else True)
                    overrides = [spec.model for spec in specs if spec.model]
                    if body.graph:
                        overrides.extend(node.config["model"] for node in body.graph.nodes
                                         if node.type == "llm" and node.config.get("model"))
                    binding = await pin_selection(conn, settings, claims, mode, body.model_selection,
                                                  tools=tools, overrides=overrides)
                    binding = await playable_binding(conn, settings, binding)
                except ProviderRateLimited as exc:
                    if exc.retry_at is None:
                        raise HTTPException(429, exc.public()) from None
                    now = await conn.fetchval("SELECT clock_timestamp()")
                    wait = max(1, math.ceil((exc.retry_at - now).total_seconds()))
                    raise HTTPException(429, exc.public(), headers={"Retry-After": str(wait)}) from None
                except ProviderUnavailable as exc:
                    raise HTTPException(422, {"code": "provider_unavailable", "message": str(exc)}) from None
            elif getattr(settings, "legacy_inference_enabled", None) is False and (
                body.graph is None or any(node.type in ("llm", "agent") for node in body.graph.nodes)
            ):
                raise HTTPException(422, {"code": "provider_unavailable",
                                          "message": "No Legible-funded model is enabled. Connect your own provider or use the editor."})
            await _reserve_admission(
                conn, claims["ws"], quota, settings.max_active_runs, settings.max_active_runs_per_workspace, mode=mode,
            )
            await conn.execute(
                f"""INSERT INTO runtime.runs
                       (id, workspace_id, user_id, demo, status, model, worker_id, lease_until, guardrail_policy)
                   VALUES ($1, $2::uuid, $3::uuid, $4, 'queued', $5, $6, {_LEASE_EXPIRY_SQL}, $7::jsonb)""",
                run_id, claims["ws"], claims["sub"], claims["demo"], settings.nvidia_model, owner,
                json.dumps(policy.snapshot()),
            )
            if body.request_id is not None:
                await conn.execute(
                    "UPDATE runtime.runs SET request_id = $2, request_digest = $3 WHERE id = $1",
                    run_id, body.request_id, digest,
                )
            if binding is not None:
                # Older runtimes can recover hosted runs during a rollback. A real
                # BYOK receipt must remain present so an older runtime fails closed.
                omit = {"consent_revisions"} if binding.consent_revisions is None else set()
                await conn.execute("UPDATE runtime.runs SET inference=$2::jsonb, model=$3 WHERE id=$1",
                                   run_id, binding.model_dump_json(exclude=omit), binding.routes[0].model_id)
            await _insert_event(conn, run_id, "run.started", {
                "demo": claims["demo"],
                "model": binding.routes[0].model_id if binding else settings.nvidia_model,
                **(binding.public() if binding else {}),
                "kind": body.kind,
                "guardrail_version": policy.version,
                "guardrail_revision": policy.revision,
            })
            await _write_findings(conn, run_id, guard)

    if body.kind == "workflow" or body.spec is not None:
        _schedule_worker(_run_builder_worker, run_id, body, owner, policy, binding)
    else:
        _schedule_worker(_run_worker, run_id, body.input, owner, policy, binding)
    return {"run_id": run_id, "status": "queued"}


@router.get("/provider-allowances")
async def provider_allowances(request: Request):
    claims = _claims_from_request(request, purpose="providers:allowances")
    settings = get_settings()
    async with (await _require_pool()).acquire() as conn:
        now = await conn.fetchval("SELECT clock_timestamp()")

        async def read(ledger, period, limit):
            today, first, reset = _usage_window(now, period)
            used = await conn.fetchval(f"""SELECT coalesce(sum(runs),0) FROM runtime.{ledger}
                                           WHERE workspace_id=$1::uuid AND day BETWEEN $2 AND $3""",
                                       claims["ws"], first, today)
            return {"limit": limit, "remaining": max(0, limit - used), "period": period, "resets_at": reset.isoformat()}

        flags = await conn.fetchrow("SELECT accepting,billing_safe FROM runtime.admission_control")
        result = {
            "hosted_free": await read("usage_daily", *_run_quota(claims)),
            "byok": await read("byok_usage_daily", "day", settings.byok_daily_limit),
            "accepting": bool(flags and flags["accepting"]),
            "hosted_available": bool(flags and flags["accepting"] and flags["billing_safe"]
                                     and await hosted_routes_available(conn, settings)),
        }
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.get("/workspace-guardrails")
async def workspace_guardrails(request: Request) -> JSONResponse:
    claims = _claims_from_request(request, purpose="policy:read")
    pool = await _require_pool()
    async with pool.acquire() as conn:
        policy = await read_policy(conn, claims["ws"])
        summary = await policy_summary(conn, claims["ws"]) if claims.get("include_summary") is True else {}
    return JSONResponse({**policy.snapshot(), **summary}, headers={"Cache-Control": "private, no-store"})


@router.put("/workspace-guardrails")
async def update_workspace_guardrails(request: Request) -> JSONResponse:
    claims = _claims_from_request(request, purpose="policy:write")
    try:
        body = await _read_bounded_json(request, 1024)
        if not isinstance(body, dict) or set(body) != {"pii_mode", "require_refund_approval", "revision"}:
            raise ValueError
        proposed = Policy(**body)
    except (TypeError, ValueError, RecursionError):
        raise HTTPException(422, "Invalid workspace policy settings") from None
    pool = await _require_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", _ADMISSION_LOCK)
            result = await change_policy(conn, claims["ws"], claims["sub"], proposed)
    if result is None:
        raise HTTPException(409, "Workspace policy has changed; reload its settings")
    return JSONResponse(result.snapshot(), headers={"Cache-Control": "private, no-store"})


@router.get("/run-requests/{request_id}")
async def run_request(request_id: UUID, request: Request) -> JSONResponse:
    claims = _claims_from_request(request)
    pool = await _require_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id, status FROM runtime.runs
               WHERE workspace_id = $1::uuid AND user_id = $2::uuid AND request_id = $3""",
            claims["ws"], claims["sub"], request_id,
        )
    headers = {"Cache-Control": "private, no-store"}
    if row is None:
        raise HTTPException(404, "run request not found", headers=headers)
    return JSONResponse({"run_id": row["id"], "status": row["status"]}, headers=headers)


@router.get("/runs/{run_id}/source", response_class=PlainTextResponse)
async def run_source(run_id: str, request: Request) -> PlainTextResponse:
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    try:
        claims = _claims_from_request(request, purpose="source:read")
        if claims.get("run_id") != run_id:
            raise HTTPException(404, "source not found")
        pool = await _require_pool()
        async with pool.acquire() as conn:
            source = await conn.fetchval(
                """SELECT events.payload ->> 'python'
                   FROM runtime.run_events AS events
                   JOIN runtime.runs AS runs ON runs.id = events.run_id
                   WHERE runs.id = $1 AND runs.workspace_id = $2::uuid
                     AND runs.user_id = $3::uuid AND events.type = 'workflow.source'
                   ORDER BY events.seq LIMIT 1""",
                run_id, claims["ws"], claims["sub"],
            )
        if not source:
            raise HTTPException(404, "source not found")
    except HTTPException as exc:
        raise HTTPException(exc.status_code, exc.detail, headers=headers) from None
    except Exception:
        raise HTTPException(503, "source unavailable", headers=headers) from None
    return PlainTextResponse(source, headers=headers)


_STREAM_LOCK = 0x4C454749424C4502
_STREAM_CAPACITY = 32
_STREAM_WORKSPACE_CAPACITY = 4
_STREAM_LEASE_SECONDS = 45
_STREAM_RENEW_SECONDS = 12


async def _reserve_stream(pool: Pool, workspace: str, lease_id: UUID) -> float:
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", _STREAM_LOCK)
            await conn.execute("DELETE FROM runtime.event_stream_leases WHERE expires_at <= clock_timestamp()")
            counts = await conn.fetchrow(
                """SELECT count(*) AS total, count(*) FILTER (WHERE workspace_id = $1::uuid) AS workspace
                   FROM runtime.event_stream_leases WHERE expires_at > clock_timestamp()""", workspace,
            )
            if counts["total"] >= _STREAM_CAPACITY or counts["workspace"] >= _STREAM_WORKSPACE_CAPACITY:
                raise HTTPException(503, {"code": "event_stream_capacity", "message": "Event streams are at capacity."},
                                    headers={"Retry-After": "5"})
            entered = time.monotonic()
            await conn.execute(
                """INSERT INTO runtime.event_stream_leases (id, workspace_id, expires_at)
                   VALUES ($1, $2::uuid, clock_timestamp() + $3 * interval '1 second')""",
                lease_id, workspace, _STREAM_LEASE_SECONDS,
            )
    return entered


async def _renew_stream(pool: Pool, lease_id: UUID) -> bool:
    async with pool.acquire() as conn:
        return bool(await conn.fetchval(
            """UPDATE runtime.event_stream_leases
               SET expires_at = clock_timestamp() + $2 * interval '1 second'
               WHERE id = $1 AND expires_at > clock_timestamp() RETURNING true""",
            lease_id, _STREAM_LEASE_SECONDS,
        ))


class _LeasedEventStream(StreamingResponse):
    def __init__(self, pool: Pool, lease_id: UUID, body: AsyncIterator[str]):
        super().__init__(
            body, media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self.pool = pool
        self.lease_id = lease_id

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await _release_stream(self.pool, self.lease_id)


async def _release_stream(pool: Pool, lease_id: UUID) -> None:
    try:
        with move_on_after(2, shield=True):
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM runtime.event_stream_leases WHERE id = $1", lease_id)
    except Exception:
        logger.exception("Could not release event stream lease")


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, request: Request) -> StreamingResponse:
    claims = _claims_from_request(request)
    pool = await _require_pool()
    async with pool.acquire() as conn:
        run = await conn.fetchrow(
            "SELECT status, user_id FROM runtime.runs WHERE id = $1 AND workspace_id = $2::uuid",
            run_id,
            claims["ws"],
        )
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")

    last_event_id = request.headers.get("last-event-id", "0")
    try:
        cursor = int(last_event_id)
        if not 0 <= cursor <= 2_147_483_647:
            raise ValueError
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid Last-Event-ID")

    lease_id = uuid4()
    try:
        leased_at = await _reserve_stream(pool, claims["ws"], lease_id)
    except HTTPException:
        raise
    except BaseException:
        await _release_stream(pool, lease_id)
        raise

    async def lease_alive() -> bool:
        nonlocal leased_at
        now = time.monotonic()
        elapsed = now - leased_at
        if elapsed >= _STREAM_LEASE_SECONDS:
            return False
        if elapsed >= _STREAM_RENEW_SECONDS:
            if not await _renew_stream(pool, lease_id):
                return False
            leased_at = now
        return True

    async def stream() -> AsyncIterator[str]:
        nonlocal cursor
        next_keep_alive = 0.0
        while True:
            if await request.is_disconnected() or not await lease_alive():
                return
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """SELECT r.status, e.seq, e.type,
                              CASE WHEN e.type = 'workflow.source' THEN '{}'::jsonb ELSE e.payload END AS payload,
                              e.created_at
                       FROM runtime.runs AS r
                       LEFT JOIN LATERAL (
                           SELECT seq, type, payload, created_at FROM runtime.run_events
                           WHERE run_id = r.id AND seq > $2 ORDER BY seq LIMIT 100
                       ) AS e ON true
                       WHERE r.id = $1 ORDER BY e.seq""",
                    run_id,
                    cursor,
                )
            if not rows or not await lease_alive():
                return
            if rows[0]["seq"] is None:
                current = rows[0]["status"]
                if current in _TERMINAL:
                    yield f"event: stream.end\ndata: {json.dumps({'status': current})}\n\n"
                    return
                now = time.monotonic()
                if now >= next_keep_alive:
                    next_keep_alive = now + 15
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.5)
                continue
            for row in rows:
                if not await lease_alive():
                    return
                cursor = row["seq"]
                if row["type"] in {"workflow.source", "model.waiting", "model.wait_decision", "model.wait_closed"} and str(run["user_id"]) != claims["sub"]:
                    continue
                payload = row["payload"]
                kind = row["type"]
                if kind == "workflow.source":
                    kind, payload = "workflow.source_available", {}
                if isinstance(payload, str):
                    payload = json.loads(payload)
                event = {
                    "run_id": run_id,
                    "seq": row["seq"],
                    "type": kind,
                    "payload": payload,
                    "ts": row["created_at"].timestamp(),
                }
                yield (
                    f"id: {cursor}\nevent: {kind}\n"
                    f"data: {json.dumps(event, separators=(',', ':'))}\n\n"
                )

    try:
        return _LeasedEventStream(pool, lease_id, stream())
    except BaseException:
        await _release_stream(pool, lease_id)
        raise


@router.post("/approvals/{approval_id}", openapi_extra=_body_schema(ApprovalBody))
async def resolve_approval(approval_id: str, request: Request):
    claims = _claims_from_request(request, expected_demo="governed-agent")
    try:
        body = ApprovalBody.model_validate(await _read_bounded_json(request, 8 * 1024))
    except (ValueError, RecursionError):
        raise HTTPException(422, "invalid approval JSON") from None
    if body.decision not in {"approved", "edited", "rejected"}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid decision")
    if body.decision == "edited" and body.arguments is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "edited arguments are required")
    if body.decision != "edited" and body.arguments is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "arguments are only valid for edits")

    pool = await _require_pool()
    expired = False
    async with pool.acquire() as conn:
        async with conn.transaction():
            run_id = await conn.fetchval(
                """SELECT r.id FROM runtime.runs r JOIN runtime.approvals a ON a.run_id = r.id
                   WHERE a.id = $1 AND a.workspace_id = $2::uuid AND r.workspace_id = $2::uuid
                   FOR UPDATE OF r""",
                approval_id, claims["ws"],
            )
            if run_id is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "approval not found")
            approval = await conn.fetchrow(
                """SELECT id, run_id, tool, arguments, status, expires_at <= clock_timestamp() AS expired
                   FROM runtime.approvals
                   WHERE id = $1 AND workspace_id = $2::uuid
                   FOR UPDATE""",
                approval_id,
                claims["ws"],
            )
            if approval is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "approval not found")
            if approval["status"] != "pending":
                raise HTTPException(status.HTTP_409_CONFLICT, "approval is no longer pending")
            if approval["expired"]:
                await conn.execute(
                    """UPDATE runtime.approvals SET status = 'expired'
                       WHERE id = $1 AND status = 'pending'""",
                    approval_id,
                )
                expired = True
            else:
                arguments = approval["arguments"]
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                if body.decision == "edited":
                    try:
                        saved = await conn.fetchval("SELECT guardrail_policy FROM runtime.runs WHERE id = $1", run_id)
                        guard = Guardrails(Policy(**json.loads(saved)) if saved is not None else BASELINE)
                        try:
                            arguments = guard.scan(body.arguments or {}, "approval_edit")
                        except GuardrailBlocked as exc:
                            await _write_findings(conn, run_id, guard)
                            # Return so the finding commits and the decision stays pending.
                            return JSONResponse({
                                "detail": {"code": "guardrail_blocked", "category": exc.category, "message": str(exc)},
                            }, status_code=422)
                        arguments = validate_tool_arguments(approval["tool"], arguments)
                    except (ValueError, ValidationError):
                        raise HTTPException(
                            status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "invalid tool arguments",
                        ) from None

                await conn.execute(
                    """UPDATE runtime.approvals
                       SET status = $2, arguments = $3::jsonb,
                           decided_by = $4::uuid, decided_at = now()
                       WHERE id = $1""",
                    approval_id,
                    body.decision,
                    json.dumps(arguments),
                    claims["sub"],
                )
    try:
        await _dispatch_workflow_resume(run_id)
    except Exception:
        logger.exception("Could not dispatch approval decision for run: %s", run_id)
    if expired:
        raise HTTPException(status.HTTP_410_GONE, "approval has expired")
    return {"approval_id": approval_id, "status": body.decision}


def validate_tool_arguments(tool: str, arguments: dict) -> dict:
    from .demos.governed_agent import validate_tool_arguments as validate

    return validate(tool, arguments)
