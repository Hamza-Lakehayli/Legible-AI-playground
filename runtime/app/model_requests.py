"""Bounded model I/O only. Tool execution and approval waits never retry here."""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

import httpx
from langchain_core.runnables import RunnableLambda

from .config import get_settings


class ModelRequestError(RuntimeError):
    """Safe to persist: contains no upstream body, URL, or credentials."""

    def __init__(self, message: str, attempts: list[dict]):
        super().__init__(message)
        self.attempts = attempts


class ModelRequestCancelled(RuntimeError):
    """The run author cancelled a slow completion."""


SLOW_RESPONSE_SECONDS = 60
WAIT_EXTENSION_SECONDS = 300
model_wait_control: ContextVar[Callable[[str, str], Awaitable[str | None]] | None] = ContextVar(
    "model_wait_control", default=None,
)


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
                            response = await client.post(
                                f"{settings.nvidia_base_url.rstrip('/')}/chat/completions",
                                headers={"Authorization": f"Bearer {settings.nvidia_api_key}"},
                                json={**body, "model": model},
                                timeout=attempt_budget,
                            )
                        response.raise_for_status()
                    except httpx.HTTPStatusError as exc:
                        status = exc.response.status_code
                        reason = f"HTTP {status}"
                        retryable = status == 429 or 500 <= status < 600
                    except (TimeoutError, httpx.TimeoutException, httpx.NetworkError) as exc:
                        reason = "connection error" if isinstance(exc, httpx.NetworkError) else "request timeout"
                        retryable = True
                    else:
                        try:
                            result = response.json()
                            message = result["choices"][0]["message"]
                            if not isinstance(message, dict):
                                raise TypeError
                        except (ValueError, TypeError, KeyError, IndexError):
                            reason = "invalid model response"
                        else:
                            content = message.get("content")
                            calls = message.get("tool_calls")
                            if (isinstance(content, str) and content.strip()) or (
                                body.get("tools") and isinstance(calls, list) and calls
                            ):
                                served = result.get("model")
                                return {**result, "_trace": {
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


# Keep the provider's raw tool-call and usage fields (including invalid tool
# arguments, which the governed loop reports) at the LangChain boundary.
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
