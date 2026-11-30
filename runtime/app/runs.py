"""Persisted run lifecycle and resumable event streams."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from functools import partial
from typing import Any, Literal
from uuid import UUID, uuid4

from asyncpg import Pool
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .auth import verify_token
from .builder import (
    AgentSpec,
    WorkflowGraph,
    execute_agent_spec,
    execute_workflow,
    validate_graph,
)
from .config import get_settings
from .db import get_pool
from .demos.governed_agent import TerminalWriteError, execute_governed_agent

router = APIRouter()
_tasks: set[asyncio.Task[None]] = set()
_TERMINAL = {"completed", "failed", "expired", "cancelled"}
_ADMISSION_LOCK = 0x4C454749424C4501
_LEASE_EXPIRY_SQL = "clock_timestamp() + interval '45 seconds'"
logger = logging.getLogger(__name__)


class StartRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: str = Field(min_length=1, max_length=5000)
    kind: Literal["agent", "workflow"] = "agent"
    spec: AgentSpec | None = None
    graph: WorkflowGraph | None = None
    agents: dict[str, AgentSpec] = Field(default_factory=dict)


class ApprovalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "edited", "rejected"]
    arguments: dict[str, Any] | None = None


async def _require_pool() -> Pool:
    pool = await get_pool()
    if pool is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Runtime database is not configured",
        )
    return pool


def _claims_from_request(request: Request, expected_demo: str | None = None) -> dict:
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
    return claims


def _runs_per_day(claims: dict) -> int:
    if "limits" not in claims:
        return 15
    limits = claims["limits"]
    value = limits.get("runs_per_day") if isinstance(limits, dict) else None
    if type(value) is not int or not 1 <= value <= 60:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid run limits")
    return value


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
            return await _insert_event(conn, run_id, event_type, payload)


async def _reserve_admission(conn: Any, workspace_id: str, limit: int, capacity: int) -> None:
    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", _ADMISSION_LOCK)
    today = await conn.fetchrow(
        """SELECT utc_now::date AS day,
                  ceil(extract(epoch FROM utc_now::date + interval '1 day' - utc_now))::integer
                      AS retry_after
           FROM (SELECT clock_timestamp() AT TIME ZONE 'UTC' AS utc_now) AS clock"""
    )
    reserved = await conn.fetchval(
        """INSERT INTO runtime.usage_daily (workspace_id, day, runs)
           VALUES ($1::uuid, $2, 1)
           ON CONFLICT (workspace_id, day) DO UPDATE SET runs = usage_daily.runs + 1
           WHERE usage_daily.runs < $3
           RETURNING runs""",
        workspace_id, today["day"], limit,
    )
    if reserved is None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Daily workspace run limit reached",
            headers={"Retry-After": str(today["retry_after"])},
        )
    active = await conn.fetchval(
        "SELECT count(*) FROM runtime.runs WHERE status IN ('queued', 'running', 'waiting')"
    )
    if active >= capacity:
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


async def recover_interrupted_runs() -> None:
    """Fail persisted work that lost its in-process model context at restart."""
    pool = await get_pool()
    if pool is None:
        return
    async with pool.acquire() as conn:
        async with conn.transaction():
            run_ids = await conn.fetch(
                """SELECT id FROM runtime.runs WHERE status IN ('queued', 'running', 'waiting')
                   AND (worker_id IS NULL OR lease_until IS NULL OR lease_until <= clock_timestamp())
                   ORDER BY id FOR UPDATE"""
            )
            if run_ids:
                await conn.execute(
                    """UPDATE runtime.approvals SET status = 'expired'
                       WHERE run_id = ANY($1::text[]) AND status = 'pending'""",
                    [row["id"] for row in run_ids],
                )
                for row in run_ids:
                    await _finish_locked(
                        conn,
                        row["id"],
                        "failed",
                        {
                            "code": "runtime_restarted",
                            "message": "The runtime restarted before this run completed.",
                        },
                    )


def _failure_payload(exc: Exception) -> dict:
    from .model_requests import ModelRequestError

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


async def _with_lease(worker, run_id: str, body, owner: UUID) -> None:
    heartbeat = asyncio.create_task(_renew_lease(run_id, owner))
    try:
        await worker(run_id, body, owner=owner)
    finally:
        heartbeat.cancel()
        result, = await asyncio.gather(heartbeat, return_exceptions=True)
        if isinstance(result, Exception):
            logger.error("Lease renewal stopped for run: %s", run_id, exc_info=result)


def _worker_callbacks(owner: UUID):
    return partial(_emit, owner=owner), partial(_set_status, owner=owner), partial(finish_run, owner=owner)


async def _run_worker(run_id: str, task_input: str, *, owner: UUID) -> None:
    emit, set_status, finish = _worker_callbacks(owner)
    try:
        await set_status(run_id, "running")
        await execute_governed_agent(run_id, task_input, emit, set_status, finish=finish)
    except asyncio.CancelledError:
        raise
    except WorkerLeaseLost:
        return
    except TerminalWriteError:
        logger.exception("Could not persist outcome for run: %s", run_id)
    except Exception as exc:
        logger.exception("Governed-agent run failed: %s", run_id)
        try:
            await finish(run_id, "failed", _failure_payload(exc))
        except WorkerLeaseLost:
            return
        except Exception:
            logger.exception("Could not persist failure for run: %s", run_id)


async def _run_builder_worker(run_id: str, body: StartRunBody, *, owner: UUID) -> None:
    emit, set_status, finish = _worker_callbacks(owner)
    try:
        await set_status(run_id, "running")
        if body.kind == "workflow":
            from .workflow_source import workflow_source

            assert body.graph is not None
            await emit(run_id, "workflow.source", {"python": workflow_source(body.graph, body.agents)})
            await execute_workflow(
                run_id,
                body.input,
                body.graph,
                body.agents,
                emit,
                set_status,
                finish=finish,
            )
        else:
            assert body.spec is not None
            await execute_agent_spec(run_id, body.input, body.spec, emit, set_status, finish=finish)
    except asyncio.CancelledError:
        raise
    except WorkerLeaseLost:
        return
    except TerminalWriteError:
        logger.exception("Could not persist outcome for run: %s", run_id)
    except Exception as exc:
        logger.exception("Builder run failed: %s", run_id)
        try:
            await finish(run_id, "failed", _failure_payload(exc))
        except WorkerLeaseLost:
            return
        except Exception:
            logger.exception("Could not persist failure for run: %s", run_id)


@router.post("/runs", status_code=status.HTTP_201_CREATED)
async def start_run(request: Request) -> dict:
    claims = _claims_from_request(request, expected_demo="governed-agent")
    daily_limit = _runs_per_day(claims)
    try:
        body = StartRunBody.model_validate(await request.json())
    except (ValueError, ValidationError) as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "input must be a JSON object with a non-empty input (maximum 5000 characters)",
        ) from exc

    if body.kind == "workflow":
        if body.graph is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "a workflow run needs a graph",
            )
        try:
            validate_graph(body.graph, body.agents)
        except ValueError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                str(exc),
            ) from exc

    pool = await _require_pool()
    run_id = f"run_{uuid4().hex}"
    owner = uuid4()
    settings = get_settings()

    async with pool.acquire() as conn:
        async with conn.transaction():
            await _reserve_admission(conn, claims["ws"], daily_limit, settings.max_active_runs)
            await conn.execute(
                f"""INSERT INTO runtime.runs
                       (id, workspace_id, user_id, demo, status, model, worker_id, lease_until)
                   VALUES ($1, $2::uuid, $3::uuid, $4, 'queued', $5, $6, {_LEASE_EXPIRY_SQL})""",
                run_id, claims["ws"], claims["sub"], claims["demo"], settings.nvidia_model, owner,
            )
            await _insert_event(conn, run_id, "run.started", {
                "demo": claims["demo"],
                "model": settings.nvidia_model,
                "kind": body.kind,
            })

    if body.kind == "workflow" or body.spec is not None:
        task = asyncio.create_task(_with_lease(_run_builder_worker, run_id, body, owner))
    else:
        task = asyncio.create_task(_with_lease(_run_worker, run_id, body.input, owner))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"run_id": run_id, "status": "queued"}


@router.get("/runs/{run_id}/source", response_class=PlainTextResponse)
async def run_source(run_id: str, request: Request) -> PlainTextResponse:
    claims = _claims_from_request(request)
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
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    return PlainTextResponse(source, headers={
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })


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

    async def stream() -> AsyncIterator[str]:
        nonlocal cursor
        next_keep_alive = 0.0
        while True:
            if await request.is_disconnected():
                return
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """SELECT r.status, e.seq, e.type, e.payload, e.created_at
                       FROM runtime.runs AS r
                       LEFT JOIN LATERAL (
                           SELECT seq, type, payload, created_at FROM runtime.run_events
                           WHERE run_id = r.id AND seq > $2 ORDER BY seq LIMIT 100
                       ) AS e ON true
                       WHERE r.id = $1 ORDER BY e.seq""",
                    run_id,
                    cursor,
                )
            if not rows:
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
                cursor = row["seq"]
                if row["type"] == "workflow.source" and str(run["user_id"]) != claims["sub"]:
                    continue
                payload = row["payload"]
                if isinstance(payload, str):
                    payload = json.loads(payload)
                event = {
                    "run_id": run_id,
                    "seq": row["seq"],
                    "type": row["type"],
                    "payload": payload,
                    "ts": row["created_at"].timestamp(),
                }
                yield (
                    f"id: {cursor}\nevent: {row['type']}\n"
                    f"data: {json.dumps(event, separators=(',', ':'))}\n\n"
                )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/approvals/{approval_id}")
async def resolve_approval(approval_id: str, request: Request, body: ApprovalBody) -> dict:
    claims = _claims_from_request(request, expected_demo="governed-agent")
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
            approval = await conn.fetchrow(
                """SELECT id, run_id, tool, arguments, status, expires_at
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
            if approval["expires_at"].timestamp() <= time.time():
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
                        arguments = validate_tool_arguments(approval["tool"], body.arguments or {})
                    except (ValueError, ValidationError) as exc:
                        raise HTTPException(
                            status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"invalid tool arguments: {exc}",
                        ) from exc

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
    if expired:
        raise HTTPException(status.HTTP_410_GONE, "approval has expired")
    return {"approval_id": approval_id, "status": body.decision}


def validate_tool_arguments(tool: str, arguments: dict) -> dict:
    from .demos.governed_agent import validate_tool_arguments as validate

    return validate(tool, arguments)
