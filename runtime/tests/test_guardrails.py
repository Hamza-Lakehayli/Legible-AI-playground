import statistics
import time

import pytest

from app.guardrails import GuardrailBlocked, Guardrails, MAX_BYTES, Policy


@pytest.mark.parametrize("value,expected", [
    ("Contact canary@example.test or +212 612-345-678", "Contact [EMAIL] or [PHONE]"),
    ("4821 costs 49.90 at 2026-12-06. Amina Example.", "4821 costs 49.90 at 2026-12-06. Amina Example."),
    ("4242 4242 4242 4241", "4242 4242 4242 4241"),
    ("Écrivez à canary@example.test.", "Écrivez à [EMAIL]."),
])
def test_text_is_bounded_and_masking_is_idempotent(value, expected):
    guard = Guardrails()
    assert guard.scan(value, "input", free_text=lambda _: True) == expected
    assert guard.scan(expected, "input", free_text=lambda _: True) == expected
    assert value not in repr(guard.drain()) or value == expected


@pytest.mark.parametrize("value,category", [
    ("4242-4242-4242-4242 beside canary@example.test", "card"),
    (4242424242424242, "card"),
    ("-----BEGIN PRIVATE KEY-----", "secret"),
    ("nvapi-" + "x" * 30, "secret"),
    ({"canary@example.test": "value"}, "email"),
    ({"order_id": "canary@example.test"}, "email"),
])
def test_never_rewrites_structured_values_or_allows_cards_and_secrets(value, category):
    guard = Guardrails()
    with pytest.raises(GuardrailBlocked) as raised:
        guard.scan(value, "input", free_text=lambda path: path == ())
    assert raised.value.category == category
    assert guard.drain()[0]["action"] == "blocked"


def test_strict_policy_and_repeated_matches():
    with pytest.raises(GuardrailBlocked):
        Guardrails(Policy(pii_mode="block")).scan("x@example.test", "output", free_text=lambda _: True)
    guard = Guardrails()
    assert guard.scan("x@example.test x@example.test", "input", free_text=lambda _: True) == "[EMAIL] [EMAIL]"
    assert guard.drain()[0]["count"] == 2
    with pytest.raises(GuardrailBlocked, match="guardrail"):
        guard.scan("x" * (MAX_BYTES + 1), "input")
    nested = "value"
    for _ in range(30):
        nested = [nested]
    with pytest.raises(GuardrailBlocked):
        guard.scan(nested, "input")


def test_detector_records_full_budget_timing():
    sample = ("Customer canary@example.test. " * (MAX_BYTES // 30))[:MAX_BYTES]
    samples = []
    for _ in range(7):
        start = time.perf_counter()
        Guardrails().scan(sample, "input", free_text=lambda _: True)
        samples.append((time.perf_counter() - start) * 1000)
    print(f"full-budget detector: median={statistics.median(samples):.1f} ms, sample max={max(samples):.1f} ms")
    assert max(samples) < 1000  # runaway regression; staging has a separate 100 ms target
