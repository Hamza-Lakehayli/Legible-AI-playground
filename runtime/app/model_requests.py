"""Bounded model I/O only. Tool execution and approval waits never retry here."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

import httpx
from langchain_core.runnables import RunnableLambda

from .config import get_settings
from .guardrails import MAX_BYTES, GuardrailBlocked, checked, current_guardrails
from .providers import ChatAdapter, ModelRequest, ModelResponse, ServingIdentityMismatch


class ModelRequestError(RuntimeError):
    """Safe to persist: contains no upstream body, URL, or credentials."""

    def __init__(self, message: str, attempts: list[dict]):
        super().__init__(message)
        self.attempts = attempts


class ModelRequestCancelled(RuntimeError):
    """The run author cancelled a slow completion."""


class HostedBudgetError(RuntimeError):
    """Safe error; budget blocks never fall back to a different model."""


class ProviderUnavailable(RuntimeError):
    """A pinned route or connection is no longer eligible for dispatch."""


class ProviderCapacityUnavailable(ProviderUnavailable):
    """The route was refused before dispatch by the shared capacity meter."""


class ProviderRateLimited(ProviderUnavailable):
    def __init__(self, deadline: datetime | Literal["indefinite"] | None):
        self.retry_at = deadline if isinstance(deadline, datetime) else None
        message = ("The provider is rate limiting requests. This route needs operator clearance before retrying."
                   if deadline == "indefinite" else
                   "The provider is rate limiting requests. Try again after the retry window.")
        super().__init__(message)

    def public(self):
        return {"code": "provider_rate_limited", "message": str(self),
                **({"retry_at": self.retry_at.isoformat()} if self.retry_at else {})}


@dataclass(frozen=True)
class DispatchTarget:
    model: str
    adapter: ChatAdapter
    max_input_tokens: int
    max_output_tokens: int
    authorize: Callable[[int], Awaitable[tuple[str | None, Any]]]
    override: bool = False
    handoff: Callable[[Any], AbstractAsyncContextManager[str]] | None = None
    record_rate_limit: Callable[[str | None], Awaitable[datetime | Literal["indefinite"]]] | None = None


inference_targets: ContextVar[tuple[DispatchTarget, ...] | None] = ContextVar("inference_targets", default=None)


reserve_hosted_attempt: ContextVar[Callable[..., Awaitable[Any]] | None] = ContextVar(
    "reserve_hosted_attempt", default=None,
)


SLOW_RESPONSE_SECONDS = 60
WAIT_EXTENSION_SECONDS = 300
model_wait_control: ContextVar[Callable[[str, str], Awaitable[str | None]] | None] = ContextVar(
    "model_wait_control", default=None,
)


def _tool_calls(raw, stage):
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 64:
        raise ValueError("Invalid model tool calls")
    calls = []
    for call in raw:
        function = call["function"]
        arguments = function.get("arguments", "{}")
        if isinstance(arguments, str):
            try:
                parsed = json.loads(arguments)
            except (ValueError, RecursionError):
                # Preserve the loop's invalid-arguments behavior without retaining raw malformed text.
                checked(arguments, stage)
                parsed = {"invalid_arguments": True}
        else:
            parsed = arguments
        name, call_id = function["name"], call["id"]
        if not isinstance(name, str) or not isinstance(call_id, str):
            raise ValueError("Invalid model tool call identifiers")
        calls.append({
            "id": checked(call_id, stage), "type": "function",
            "function": {"name": checked(name, stage), "arguments": json.dumps(checked(parsed, stage))},
        })
    return calls


def _safe_message(raw: dict, stage: str, *, provider_response: bool = False) -> dict:
    message = {}
    if "role" in raw or (provider_response and raw.get("tool_calls")):
        role = "assistant" if provider_response else raw["role"]
        if role not in ("assistant", "system", "user", "tool"):
            raise ValueError("Invalid model message role")
        message["role"] = role
    if "content" in raw:
        content = raw["content"]
        if content is not None and not isinstance(content, str):
            raise ValueError("Invalid model message content")
        message["content"] = checked(content, stage, free_text=lambda _: True)
    if "tool_calls" in raw:
        message["tool_calls"] = _tool_calls(raw["tool_calls"], stage)
    if "tool_call_id" in raw and not provider_response:
        message["tool_call_id"] = checked(raw["tool_call_id"], stage)
    return message


def _block_model_size(stage):
    guard = current_guardrails()
    if guard:
        guard.record(stage, "scan_limit", "bounded-scan", "blocked")
    raise GuardrailBlocked("scan_limit")


async def _bounded_reply(response):
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        _block_model_size("model_output")
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > MAX_BYTES:
            _block_model_size("model_output")
        data.extend(chunk)
    return data


async def _open_model_response(stack, client, target, payload, key, reservation, timeout):
    authority = target.handoff(reservation) if target.handoff else nullcontext(key)
    async with authority as secret:
        return await stack.enter_async_context(client.stream(
            "POST", f"{target.adapter.endpoint}/chat/completions",
            headers={"Authorization": f"Bearer {secret}", "Accept-Encoding": "identity"},
            json=payload, timeout=timeout, follow_redirects=False,
        ))


async def _request_with_budget(body: ModelRequest, *, extension: float = 0) -> ModelResponse:
    settings = get_settings()
    targets = inference_targets.get()
    if targets is None:
        if not settings.nvidia_api_key:
            raise ModelRequestError("NVIDIA_API_KEY is not configured", [])
        primary = body["model"]
        models = [primary]
        if settings.fallback_model and settings.fallback_model != primary:
            models.append(settings.fallback_model)
        adapter = ChatAdapter("legacy", settings.nvidia_base_url.rstrip("/"))
        reserve = reserve_hosted_attempt.get()

        def legacy_target(model):
            async def authorize(max_tokens):
                hold = await reserve(model, max_tokens) if reserve else None
                return settings.nvidia_api_key, hold
            return DispatchTarget(model, adapter, MAX_BYTES, 20_000, authorize)

        targets = tuple(legacy_target(model) for model in models)
    if not targets:
        raise ProviderUnavailable("No approved model route is available for this run.")
    preference = body.get("node_model")
    if preference and targets[0].adapter.provider != "legacy":
        targets = tuple(target for target in targets
                        if (target.override or len(targets) == 1 or target is targets[0]) and
                        f"{target.adapter.provider}:{target.model}" == preference)
        if not targets:
            raise ProviderUnavailable("The node's confirmed model is no longer available.")
    else:
        targets = tuple(target for target in targets if not target.override)
    attempts: list[dict] = []
    budget = settings.model_request_budget_seconds
    deadline = asyncio.get_running_loop().time() + budget + extension
    try:
        # HTTPX timeouts bound individual I/O operations. asyncio.timeout also
        # bounds their combined wall time, including both model attempts.
        async with asyncio.timeout_at(deadline):
            client_options = {} if targets[0].adapter.provider == "legacy" else {"trust_env": False}
            async with httpx.AsyncClient(**client_options) as client:
                for index, target in enumerate(targets):
                    model = target.model
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise TimeoutError
                    attempt: dict = {"model": model}
                    started = asyncio.get_running_loop().time()
                    if target.adapter.provider != "legacy":
                        attempt["provider"] = target.adapter.provider
                    attempts.append(attempt)
                    try:
                        # Leave time for the fallback even when the primary
                        # connects successfully but never returns a response.
                        attempt_budget = min(remaining, budget / 2) if index == 0 and len(targets) == 2 else remaining
                        async with asyncio.timeout(attempt_budget):
                            messages = [_safe_message(message, "model_input") for message in body["messages"]]
                            payload = {**body, "model": model, "messages": messages}
                            payload.pop("node_model", None)
                            if target.adapter.provider != "legacy":
                                payload["max_tokens"] = min(body.get("max_tokens", 700), target.max_output_tokens)
                            payload = target.adapter.payload(payload)
                            payload_bytes = len(json.dumps(payload, ensure_ascii=False).encode())
                            if payload_bytes > MAX_BYTES or (
                                target.adapter.provider != "legacy" and payload_bytes + 1024 > target.max_input_tokens
                            ):
                                _block_model_size("model_input")
                            key, reservation = await target.authorize(
                                payload.get("max_completion_tokens", payload.get("max_tokens")),
                            )
                            if target.adapter.provider != "legacy" and reservation is not None:
                                attempt["attempt_id"] = str(getattr(reservation, "attempt_id", getattr(reservation, "id", "")))
                            async with AsyncExitStack() as stack:
                                response = await _open_model_response(
                                    stack, client, target, payload, key, reservation, attempt_budget,
                                )
                                response.raise_for_status()
                                data = await _bounded_reply(response)
                    except httpx.HTTPStatusError as exc:
                        status = exc.response.status_code
                        if status == 429 and target.adapter.provider != "legacy":
                            retry_at = None
                            if target.record_rate_limit is not None:
                                retry_at = await target.record_rate_limit(exc.response.headers.get("Retry-After"))
                            raise ProviderRateLimited(retry_at) from None
                        reason = f"HTTP {status}"
                        retryable = (status == 429 and target.adapter.provider == "legacy") or 500 <= status < 600
                    except ProviderCapacityUnavailable:
                        if index == len(targets) - 1:
                            raise
                        reason = "shared provider capacity exhausted"
                        retryable = True
                    except (TimeoutError, httpx.TimeoutException, httpx.NetworkError) as exc:
                        reason = "connection error" if isinstance(exc, httpx.NetworkError) else "request timeout"
                        retryable = True
                    else:
                        try:
                            result = json.loads(data)
                            target.adapter.validate_identity(result, model)
                            if reservation is not None and isinstance(result, dict):
                                await reservation.settle(result.get("usage"))
                            choice = result["choices"][0]
                            raw = choice.get("message")
                            if target.adapter.provider != "legacy" and (
                                choice.get("finish_reason") == "content_filter"
                                or isinstance(raw, dict) and raw.get("refusal")
                            ):
                                attempt.update(error="provider refusal", outcome="failed")
                                raise ModelRequestError("The provider declined this model request.", attempts)
                            if not isinstance(raw, dict):
                                raise TypeError
                            message = _safe_message(raw, "model_output", provider_response=True)
                            served = result.get("model")
                            served = checked(served, "model_output") if isinstance(served, str) else None
                        except GuardrailBlocked:
                            raise
                        except ServingIdentityMismatch:
                            attempt.update(error="serving identity mismatch", outcome="failed")
                            raise ModelRequestError("The provider returned an unapproved serving identity.", attempts) from None
                        except (ValueError, TypeError, KeyError, IndexError, RecursionError, AttributeError):
                            reason = "invalid model response"
                        else:
                            content = message.get("content")
                            calls = message.get("tool_calls")
                            if (isinstance(content, str) and content.strip()) or (
                                body.get("tools") and isinstance(calls, list) and calls
                            ):
                                usage = result.get("usage")
                                usage = {
                                    key: usage[key] for key in ("prompt_tokens", "completion_tokens")
                                    if isinstance(usage, dict) and type(usage.get(key)) is int
                                    and 0 <= usage[key] <= 2**31 - 1
                                }
                                trace = {
                                    "model": served if isinstance(served, str) and served else model,
                                    "attempts": attempts,
                                }
                                if target.adapter.provider != "legacy":
                                    attempt["outcome"] = "returned"
                                    attempt["latency_ms"] = round((asyncio.get_running_loop().time() - started) * 1000)
                                    trace["provider"] = target.adapter.provider
                                    trace["usage_status"] = "reported" if len(usage) == 2 else "unknown"
                                    finish = choice.get("finish_reason")
                                    if finish in ("stop", "length", "tool_calls", "content_filter"):
                                        trace["finish_reason"] = finish
                                return {"choices": [{"message": message}], "usage": usage, "_trace": trace}
                            reason = "empty model response"
                        retryable = True

                    attempt["error"] = reason
                    if target.adapter.provider != "legacy":
                        attempt["outcome"] = "failed"
                        attempt["latency_ms"] = round((asyncio.get_running_loop().time() - started) * 1000)
                    if not retryable or index == len(targets) - 1:
                        raise ModelRequestError(f"Model request failed ({reason}).", attempts) from None
    except TimeoutError:
        if attempts:
            attempts[-1]["error"] = "deadline exceeded"
        raise ModelRequestError(f"Model request exceeded its {budget:g}s budget.", attempts) from None
    except httpx.RequestError:
        raise ModelRequestError("Model transport failed.", attempts) from None
    raise ModelRequestError("Model request could not be completed.", attempts)


_model_request = RunnableLambda(_request_with_budget, name="provider_chat_completion")


async def request_completion(body: dict[str, Any]) -> dict:
    control = model_wait_control.get()
    if control is None:
        return await _model_request.ainvoke(body)
    return await _supervise_completion(body, control)


async def _supervise_completion(body: dict, control: Callable[[str, str], Awaitable[str | None]]) -> dict:
    loop = asyncio.get_running_loop()
    budget = get_settings().model_request_budget_seconds
    started = loop.time()
    deadline = started + budget
    request_id = uuid4().hex
    task = asyncio.create_task(_model_request.ainvoke(body, extension=WAIT_EXTENSION_SECONDS))
    prompted = False
    extended = False
    try:
        done, _ = await asyncio.wait({task}, timeout=min(SLOW_RESPONSE_SECONDS, budget))
        if done:
            return task.result()
        if loop.time() < deadline:
            await control(request_id, "prompt")
            prompted = True
        while prompted:
            done, _ = await asyncio.wait({task}, timeout=max(0, min(1, deadline - loop.time())))
            action = await control(request_id, "close" if done else "status")
            if done:
                prompted = False
            if action == "cancel":
                raise ModelRequestCancelled
            if action == "keep" and not extended:
                deadline += WAIT_EXTENSION_SECONDS
                extended = True
            if done:
                return task.result()
            if loop.time() >= deadline:
                # Serialize the deadline transition with the author's action.
                action = await control(request_id, "close" if extended else "expire")
                if action == "keep" and not extended:
                    deadline += WAIT_EXTENSION_SECONDS
                    extended = True
                    continue
                prompted = False
                if action == "cancel":
                    raise ModelRequestCancelled
                break
        limit = budget + (WAIT_EXTENSION_SECONDS if extended else 0)
        raise ModelRequestError(f"The model did not respond within {limit:g} seconds.", [])
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if prompted:
            await control(request_id, "close")
