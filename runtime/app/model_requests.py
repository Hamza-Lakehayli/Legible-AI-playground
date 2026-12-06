"""Bounded model I/O only. Tool execution and approval waits never retry here."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

import httpx
from langchain_core.runnables import RunnableLambda

from .config import get_settings
from .guardrails import MAX_BYTES, GuardrailBlocked, checked, current_guardrails


class ModelRequestError(RuntimeError):
    """Safe to persist: contains no upstream body, URL, or credentials."""

    def __init__(self, message: str, attempts: list[dict]):
        super().__init__(message)
        self.attempts = attempts


class ModelRequestCancelled(RuntimeError):
    """The run author cancelled a slow completion."""


class HostedBudgetError(RuntimeError):
    """Safe error; budget blocks never fall back to a different model."""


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


async def _request_with_budget(body: dict[str, Any], *, extension: float = 0) -> dict:
    settings = get_settings()
    if not settings.nvidia_api_key:
        raise ModelRequestError("NVIDIA_API_KEY is not configured", [])

    primary = body["model"]
    models = [primary]
    if settings.fallback_model and settings.fallback_model != primary:
        models.append(settings.fallback_model)
    attempts: list[dict] = []
    budget = settings.model_request_budget_seconds
    deadline = asyncio.get_running_loop().time() + budget + extension
    try:
        # HTTPX timeouts bound individual I/O operations. asyncio.timeout also
        # bounds their combined wall time, including both model attempts.
        async with asyncio.timeout_at(deadline):
            async with httpx.AsyncClient() as client:
                for index, model in enumerate(models):
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise TimeoutError
                    attempt: dict = {"model": model}
                    attempts.append(attempt)
                    try:
                        # Leave time for the fallback even when the primary
                        # connects successfully but never returns a response.
                        attempt_budget = min(remaining, budget / 2) if index == 0 and len(models) == 2 else remaining
                        async with asyncio.timeout(attempt_budget):
                            messages = [_safe_message(message, "model_input") for message in body["messages"]]
                            payload = {**body, "model": model, "messages": messages}
                            if len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_BYTES:
                                _block_model_size("model_input")
                            reserve = reserve_hosted_attempt.get()
                            reservation = await reserve(model, body.get("max_tokens")) if reserve else None
                            async with client.stream(
                                "POST",
                                f"{settings.nvidia_base_url.rstrip('/')}/chat/completions",
                                headers={"Authorization": f"Bearer {settings.nvidia_api_key}",
                                         "Accept-Encoding": "identity"},
                                json=payload,
                                timeout=attempt_budget,
                            ) as response:
                                response.raise_for_status()
                                data = await _bounded_reply(response)
                    except httpx.HTTPStatusError as exc:
                        status = exc.response.status_code
                        reason = f"HTTP {status}"
                        retryable = status == 429 or 500 <= status < 600
                    except (TimeoutError, httpx.TimeoutException, httpx.NetworkError) as exc:
                        reason = "connection error" if isinstance(exc, httpx.NetworkError) else "request timeout"
                        retryable = True
                    else:
                        try:
                            result = json.loads(data)
                            if reservation is not None and isinstance(result, dict):
                                await reservation.settle(result.get("usage"))
                            raw = result["choices"][0]["message"]
                            if not isinstance(raw, dict):
                                raise TypeError
                            message = _safe_message(raw, "model_output", provider_response=True)
                            served = result.get("model")
                            served = checked(served, "model_output") if isinstance(served, str) else None
                        except GuardrailBlocked:
                            raise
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
                                return {"choices": [{"message": message}], "usage": usage, "_trace": {
                                    "model": served if isinstance(served, str) and served else model,
                                    "attempts": attempts,
                                }}
                            reason = "empty model response"
                        retryable = True

                    attempt["error"] = reason
                    if not retryable or index == len(models) - 1:
                        raise ModelRequestError(f"Model request failed ({reason}).", attempts) from None
    except TimeoutError:
        if attempts:
            attempts[-1]["error"] = "deadline exceeded"
        raise ModelRequestError(f"Model request exceeded its {budget:g}s budget.", attempts) from None
    except httpx.RequestError:
        raise ModelRequestError("Model transport failed.", attempts) from None
    raise ModelRequestError("Model request could not be completed.", attempts)


_model_request = RunnableLambda(_request_with_budget, name="nvidia_chat_completion")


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
