import asyncio
from contextlib import asynccontextmanager
import json

import httpx
import pytest

from app import model_requests as models
from app.config import Settings

_COMPLETION = {"choices": [{"message": {"content": "Done."}}]}

def setup_client(monkeypatch, handler, **settings):
    monkeypatch.setattr(models, "get_settings", lambda: Settings(
        _env_file=None, nvidia_api_key="test-only", nvidia_model="primary", **settings,
    ))
    client = httpx.AsyncClient
    monkeypatch.setattr(models.httpx, "AsyncClient", lambda: client(transport=httpx.MockTransport(handler)))


def run():
    return asyncio.run(models.request_completion({"model": "primary", "messages": []}))


@pytest.mark.parametrize("status", [429, 500, 503])
def test_fallback_is_attributed(monkeypatch, status):
    calls = []

    async def handler(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(status if len(calls) == 1 else 200, json=_COMPLETION)

    setup_client(monkeypatch, handler, fallback_model="secondary")
    result = run()
    assert calls == ["primary", "secondary"]
    assert result["_trace"] == {"model": "secondary", "attempts": [
        {"model": "primary", "error": f"HTTP {status}"}, {"model": "secondary"},
    ]}


def test_each_fallback_attempt_needs_a_new_budget_reservation(monkeypatch):
    calls, reservations = [], []

    async def handler(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(503)

    async def reserve(model, _max_tokens):
        reservations.append(model)
        if model == "secondary":
            raise models.HostedBudgetError("budget reached")
        return None

    setup_client(monkeypatch, handler, fallback_model="secondary")
    token = models.reserve_hosted_attempt.set(reserve)
    try:
        with pytest.raises(models.HostedBudgetError, match="budget reached"):
            run()
    finally:
        models.reserve_hosted_attempt.reset(token)
    assert reservations == ["primary", "secondary"]
    assert calls == ["primary"]


@pytest.mark.parametrize("status", [400, 401, 403, 422])
def test_non_retryable_errors_are_sanitized(monkeypatch, status):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(status, text="secret-upstream-body")

    setup_client(monkeypatch, handler, fallback_model="secondary")
    with pytest.raises(models.ModelRequestError) as caught:
        run()
    assert len(calls) == 1
    assert "secret" not in str(caught.value)
    assert "test-only" not in str(caught.value)


def test_fallback_exhaustion_and_unset_default(monkeypatch):
    async def handler(request):
        return httpx.Response(503)

    setup_client(monkeypatch, handler, fallback_model="secondary")
    with pytest.raises(models.ModelRequestError) as caught:
        run()
    assert len(caught.value.attempts) == 2

    monkeypatch.setattr(models, "get_settings", lambda: Settings(_env_file=None, nvidia_api_key="test-only"))
    with pytest.raises(models.ModelRequestError) as caught:
        run()
    assert len(caught.value.attempts) == 1


def test_shared_deadline_cancels_fallback(monkeypatch):
    calls, cancelled = [], []

    async def handler(request):
        calls.append(json.loads(request.content)["model"])
        if len(calls) == 1:
            await asyncio.sleep(0.03)
            return httpx.Response(429)
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.append(True)
        return httpx.Response(200, json=_COMPLETION)

    setup_client(monkeypatch, handler, fallback_model="secondary", model_request_budget_seconds=0.06)
    with pytest.raises(models.ModelRequestError, match="0.06s budget") as caught:
        run()
    assert cancelled == [True]
    assert calls == ["primary", "secondary"]
    assert caught.value.attempts[-1]["error"] == "deadline exceeded"


def test_stalled_primary_reserves_time_for_fallback(monkeypatch):
    calls = []

    async def handler(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == "primary":
            await asyncio.Event().wait()
        return httpx.Response(200, json=_COMPLETION)

    setup_client(monkeypatch, handler, fallback_model="secondary", model_request_budget_seconds=0.1)
    assert run()["_trace"] == {"model": "secondary", "attempts": [
        {"model": "primary", "error": "request timeout"}, {"model": "secondary"},
    ]}
    assert calls == ["primary", "secondary"]


def test_reasoning_only_reply_uses_fallback(monkeypatch):
    async def handler(request):
        if json.loads(request.content)["model"] == "primary":
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None, "reasoning_content": "Internal reasoning",
            }}]})
        return httpx.Response(200, json=_COMPLETION)

    setup_client(monkeypatch, handler, fallback_model="secondary")
    assert run()["_trace"]["attempts"] == [
        {"model": "primary", "error": "empty model response"}, {"model": "secondary"},
    ]


@pytest.mark.parametrize(("provider", "change", "message"), [
    ("openai", {}, {"content": None, "finish_reason": "content_filter"}),
    ("openai", {}, {"content": "filtered text", "finish_reason": "content_filter"}),
    ("openai", {}, {"content": "refused text", "refusal": "private refusal"}),
    ("openai", {"model": "unexpected"}, {"content": "text"}),
    ("openrouter", {"provider": "unexpected"}, {"content": "text"}),
])
def test_terminal_response_never_dispatches_a_fallback(monkeypatch, provider, change, message):
    calls, settlements = [], []

    async def handler(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == "secondary":
            return httpx.Response(200, json={"model": model, **_COMPLETION})
        result = {"model": model, "provider": "Expected", "usage": {"prompt_tokens": 5, "completion_tokens": 1}, "choices": [{
            "message": {key: value for key, value in message.items() if key != "finish_reason"},
            "finish_reason": message.get("finish_reason"),
        }], **change}
        return httpx.Response(200, json=result)

    client = httpx.AsyncClient
    monkeypatch.setattr(models.httpx, "AsyncClient",
                        lambda **opts: client(transport=httpx.MockTransport(handler), **opts))

    class Reservation:
        async def settle(self, usage):
            settlements.append(usage)

    async def authorize(_):
        return "fixture", Reservation()

    targets = (
        models.DispatchTarget("primary", models.ChatAdapter(provider, "https://fixture.test", "expected", "Expected"),
                              8192, 700, authorize),
        models.DispatchTarget("secondary", models.ChatAdapter("groq", "https://fixture.test"),
                              8192, 700, authorize),
    )
    token = models.inference_targets.set(targets)
    try:
        with pytest.raises(models.ModelRequestError) as failure:
            run()
        assert calls == ["primary"]
        assert "private refusal" not in str(failure.value)
        assert len(settlements) == (0 if change else 1)
    finally:
        models.inference_targets.reset(token)


@pytest.mark.parametrize("cancel", [False, True])
def test_handoff_covers_send_and_releases_before_body(monkeypatch, cancel):
    async def scenario():
        active = False
        sent = asyncio.Event()

        @asynccontextmanager
        async def handoff(reservation):
            nonlocal active
            assert reservation is None
            active = True
            try:
                yield "fixture"
            finally:
                active = False

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                assert not active
                yield json.dumps({"model": "primary", **_COMPLETION}).encode()

        async def handler(request):
            assert active and request.headers["Authorization"] == "Bearer fixture"
            sent.set()
            if cancel:
                await asyncio.Future()
            return httpx.Response(200, stream=Body())

        async def authorize(_):
            return None, None

        client = httpx.AsyncClient
        monkeypatch.setattr(models.httpx, "AsyncClient",
                            lambda **opts: client(transport=httpx.MockTransport(handler), **opts))
        token = models.inference_targets.set((models.DispatchTarget(
            "primary", models.ChatAdapter("openai", "https://fixture.test"),
            8192, 700, authorize, handoff=handoff,
        ),))
        try:
            task = asyncio.create_task(models._request_with_budget({"model": "primary", "messages": []}))
            await asyncio.wait_for(sent.wait(), 2)
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                await task
            assert not active
        finally:
            models.inference_targets.reset(token)

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["keep", "cancel", "pending"])
def test_slow_completion_prompt_controls_the_same_request(monkeypatch, action):
    calls = []
    operations = []
    cancelled = []

    async def handler(request):
        calls.append(request)
        try:
            await asyncio.sleep(0.15)
            return httpx.Response(200, json=_COMPLETION)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def control(request_id, operation):
        operations.append((request_id, operation))
        return action

    setup_client(monkeypatch, handler, model_request_budget_seconds=0.09)
    monkeypatch.setattr(models, "SLOW_RESPONSE_SECONDS", 0.02)
    monkeypatch.setattr(models, "WAIT_EXTENSION_SECONDS", 0.3)

    async def run_controlled():
        token = models.model_wait_control.set(control)
        try:
            return await models.request_completion({"model": "primary", "messages": []})
        finally:
            models.model_wait_control.reset(token)

    if action == "keep":
        assert asyncio.run(run_controlled())["choices"] == _COMPLETION["choices"]
        assert not cancelled
    else:
        error = models.ModelRequestCancelled if action == "cancel" else models.ModelRequestError
        with pytest.raises(error):
            asyncio.run(run_controlled())
        assert cancelled == [True]
    assert len(calls) == 1
    assert operations[0][1] == "prompt"
    assert len({identifier for identifier, _ in operations}) == 1


def test_external_cancellation_is_not_retried(monkeypatch):
    async def handler(request):
        raise asyncio.CancelledError

    setup_client(monkeypatch, handler, fallback_model="secondary")
    with pytest.raises(asyncio.CancelledError):
        run()


def test_approval_wait_is_outside_each_model_request_budget(monkeypatch):
    from app.demos import governed_agent
    from tests.test_runs import _Pool, _async_value

    calls = []

    async def handler(request):
        calls.append(True)
        message = {"tool_calls": [{"id": "refund_1", "function": {
            "name": "orders_refund", "arguments": '{"order_id":"4821","amount":"49.90"}',
        }}]} if len(calls) == 1 else {"content": "Done after approval."}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    setup_client(monkeypatch, handler, model_request_budget_seconds=0.03)
    monkeypatch.setattr(governed_agent, "get_pool", lambda: _async_value(_Pool()))

    async def completion(messages, **kwargs):
        return await models.request_completion({"model": "primary", "messages": messages, "tools": governed_agent._TOOLS})

    async def approval_and_tool(*args, **kwargs):
        await asyncio.sleep(0.06)  # Longer than the model budget; still allowed.
        return {"success": True}

    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(governed_agent, "_request_completion", completion)
    monkeypatch.setattr(governed_agent, "_invoke_tool", approval_and_tool)
    result = asyncio.run(governed_agent._agent_loop(
        "run_test", [], workspace_id="ws", user_id="user", emit=noop,
        set_status=noop, finalize=False,
    ))
    assert result["text"] == "Done after approval."
    assert len(calls) == 2
