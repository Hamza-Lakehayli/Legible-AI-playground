import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.demos.governed_agent import (
    _execute_mock_tool,
    validate_tool_arguments,
)
from app.demos import governed_agent
from tests.test_runs import _Pool, _async_value


def test_lookup_requires_a_valid_order_id() -> None:
    arguments = validate_tool_arguments("orders.lookup", {"order_id": "4821"})

    lookup = _execute_mock_tool("orders.lookup", arguments)
    assert lookup["found"] is True
    assert "already approved" in lookup["note"]
    assert _execute_mock_tool(
        "orders.lookup",
        {"order_id": "unknown"},
    )["found"] is False

    with pytest.raises(ValidationError):
        validate_tool_arguments("orders.lookup", {"order_id": "4821", "url": "https://example.test"})


def test_refund_tool_only_changes_the_seeded_demo_record() -> None:
    args = validate_tool_arguments(
        "orders.refund",
        {"order_id": "4821", "amount": "49.90"},
    )
    result = _execute_mock_tool("orders.refund", args)

    assert result["success"] is True
    assert result["amount"] == str(Decimal("49.90"))
    assert result["order_id"] == "4821"
    assert _execute_mock_tool(
        "orders.refund",
        {"order_id": "4821", "amount": "1.00"},
    )["success"] is False


def test_model_tool_names_are_mapped_to_curated_tools() -> None:
    from app.demos.governed_agent import _tool_id

    assert _tool_id("orders_lookup") == "orders.lookup"
    assert _tool_id("orders_refund") == "orders.refund"
    assert _tool_id("unknown") is None


@pytest.mark.parametrize("decision", ["edited", "expired"])
def test_approval_at_the_expiry_boundary_emits_one_recorded_outcome(monkeypatch, decision):
    pool = _Pool()
    events = []
    actor = uuid4()
    arguments = {"order_id": "4821", "amount": "49.90"}
    monkeypatch.setattr(governed_agent, "get_pool", lambda: _async_value(pool))
    monkeypatch.setattr(governed_agent, "_APPROVAL_TIMEOUT_SECONDS", 0)

    async def read_decision(*_):
        return {"status": "edited", "arguments": arguments, "decided_by": actor}

    monkeypatch.setattr(pool.connection, "fetchrow", read_decision)

    async def emit(_run, kind, payload):
        events.append((kind, payload))

    writes = SimpleNamespace(
        create=lambda *_: _async_value(None),
        expire=lambda *_: _async_value(decision == "expired"),
    )
    result = asyncio.run(governed_agent._pending_approval(
        "run", "workspace", str(uuid4()), "orders.refund", arguments, emit, None, writes=writes,
    ))
    assert result == (decision, arguments if decision == "edited" else None)
    assert len(events) == 1 and events[0][0] == "approval.resolved"
    assert events[0][1]["decided_by"] == (str(actor) if decision == "edited" else None)
