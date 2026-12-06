"""Versioned, bounded local checks for supported personal data and secrets."""

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
import re
from typing import Any


RULE_VERSION = 1
MAX_BYTES = 512 * 1024
MAX_DEPTH = 24
MAX_ITEMS = 24_000
Path = tuple[str | int, ...]

_PATTERNS = (
    ("secret", "secret-format", re.compile(
        r"-----BEGIN (?:[A-Z0-9]{1,16} ){0,3}PRIVATE KEY-----"
        r"|(?<![\w-])(?:sk-(?:proj-)?[a-zA-Z0-9_-]{20,}|nvapi-[a-zA-Z0-9_-]{20,}"
        r"|ghp_[a-zA-Z0-9]{30,}|github_pat_[a-zA-Z0-9_]{30,})"
    )),
    ("card", "payment-card", re.compile(
        r"(?<![\d+])(?<![\d+][ -])\d(?:[ -]?\d){12,18}(?![ -]?\d)", re.ASCII,
    )),
    ("email", "email-address", re.compile(
        r"(?<![\w.!#$%&'*+/=?^`{|}~-])[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}"
        r"@[a-z0-9](?:[a-z0-9-]{0,62}\.[a-z0-9]){1,8}[a-z0-9-]{0,62}(?![\w-])",
        re.ASCII | re.IGNORECASE,
    )),
    ("phone", "international-phone", re.compile(
        r"(?<![\w+])\+[1-9](?:[ .()-]{0,3}\d){7,14}(?![ .()-]{0,3}\d)", re.ASCII,
    )),
)


@dataclass(frozen=True)
class Policy:
    pii_mode: str = "redact"
    require_refund_approval: bool = False
    revision: int = 0
    version: int = RULE_VERSION

    def __post_init__(self):
        if (
            self.pii_mode not in ("redact", "block")
            or type(self.require_refund_approval) is not bool
            or type(self.revision) is not int or self.revision < 0
            or type(self.version) is not int or self.version != RULE_VERSION
        ):
            raise ValueError("Unsupported guardrail policy")

    def snapshot(self):
        return asdict(self)


BASELINE = Policy()


class GuardrailBlocked(ValueError):
    def __init__(self, category: str):
        self.category = category
        super().__init__("A guardrail blocked data. Remove the flagged data or use a synthetic example.")


@dataclass
class Guardrails:
    policy: Policy = BASELINE
    findings: dict[tuple[str, str, str, str], int] = field(default_factory=dict)

    def record(self, stage, category, rule, action):
        key = (stage, category, rule, action)
        self.findings[key] = min(1000, self.findings.get(key, 0) + 1)

    def drain(self):
        events = [
            {"stage": stage, "category": category, "rule": rule, "action": action,
             "count": count, "version": self.policy.version, "revision": self.policy.revision}
            for (stage, category, rule, action), count in self.findings.items()
        ]
        self.findings.clear()
        return events

    def scan(self, value: Any, stage: str, *, free_text: Callable[[Path], bool] | None = None) -> Any:
        """Return a safe JSON tree; matching structured values and keys are rejected."""
        bytes_left, items_left = MAX_BYTES, MAX_ITEMS

        def charge(text: str) -> None:
            nonlocal bytes_left
            if len(text) > bytes_left:
                raise GuardrailBlocked("scan_limit")
            try:
                bytes_left -= len(text.encode())
            except UnicodeError:
                raise GuardrailBlocked("scan_limit") from None
            if bytes_left < 0:
                raise GuardrailBlocked("scan_limit")

        def walk(item: Any, path: Path):
            nonlocal items_left
            items_left -= 1
            if len(path) > MAX_DEPTH or items_left < 0:
                raise GuardrailBlocked("scan_limit")
            if isinstance(item, str):
                charge(item)
                return self._scan_text(item, stage, free_text is not None and free_text(path))
            if isinstance(item, dict):
                clean = {}
                for key, child in item.items():
                    if not isinstance(key, str):
                        raise GuardrailBlocked("scan_limit")
                    charge(key)
                    self._scan_text(key, stage, False)
                    clean[key] = walk(child, (*path, key))
                return clean
            if isinstance(item, list):
                return [walk(child, (*path, index)) for index, child in enumerate(item)]
            if type(item) is int and 10**12 <= abs(item) < 10**19:
                self._scan_text(str(abs(item)), stage, False)
            return item

        try:
            return walk(value, ())
        except GuardrailBlocked as exc:
            if exc.category == "scan_limit":
                self.record(stage, "scan_limit", "bounded-scan", "blocked")
            raise

    def _scan_text(self, text, stage, can_redact):
        possible = {
            "secret": "-" in text or "_" in text,
            "email": "@" in text,
            "phone": "+" in text,
            "card": re.search(r"[0-9]", text) is not None,
        }
        for category, rule, pattern in _PATTERNS:
            if not possible[category]:
                continue

            def apply(match):
                if category == "card" and not _valid_card(match[0]):
                    return match[0]
                if category in ("secret", "card") or not can_redact or self.policy.pii_mode == "block":
                    self.record(stage, category, rule, "blocked")
                    raise GuardrailBlocked(category)
                self.record(stage, category, rule, "redacted")
                return f"[{category.upper()}]"

            text = pattern.sub(apply, text)
        return text


def _valid_card(candidate: str) -> bool:
    digits = [int(digit) for digit in candidate if digit.isdigit()]
    total = 0
    for i, digit in enumerate(reversed(digits)):
        doubled = digit * 2 if i % 2 else digit
        total += doubled - 9 if doubled > 9 else doubled
    return total % 10 == 0


_current: ContextVar[Guardrails | None] = ContextVar("guardrails", default=None)


@contextmanager
def enforcement(guardrails: Guardrails):
    token = _current.set(guardrails)
    try:
        yield guardrails
    finally:
        _current.reset(token)


def current_guardrails() -> Guardrails | None:
    return _current.get()


def checked(value, stage, *, free_text=None):
    guardrails = current_guardrails()
    return guardrails.scan(value, stage, free_text=free_text) if guardrails else value


def free_workflow_text(path: Path) -> bool:
    if path in (("input",), ("graph", "name")):
        return True
    if path[:1] == ("spec",) or path[:1] == ("agents",):
        return len(path) == (2 if path[0] == "spec" else 3) and path[-1] in {
            "name", "description", "system_prompt",
        }
    if path[:2] != ("graph", "nodes"):
        return False
    return (len(path) == 4 and path[-1] == "label") or (
        len(path) == 5 and path[3] == "config" and path[-1] in ("input", "prompt")
    )
