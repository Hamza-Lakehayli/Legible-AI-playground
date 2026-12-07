"""Wave A catalogue and a shared OpenAI Chat transport; no caller-owned URLs."""

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Literal, NotRequired, TypedDict
import re

from pydantic import BaseModel, ConfigDict, Field


Funding = Literal["hosted_free", "byok"]
Provider = Literal["openai", "groq", "openrouter"]
ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
CHECK_PATHS = {"openai": "/models", "groq": "/models", "openrouter": "/key"}


class ModelRequest(TypedDict):
    model: str
    messages: list[dict]
    max_tokens: NotRequired[int]
    temperature: NotRequired[float]
    tools: NotRequired[list[dict]]
    tool_choice: NotRequired[str]
    node_model: NotRequired[str]


class ModelResponse(TypedDict):
    choices: list[dict]
    usage: dict[str, int]
    _trace: dict


class ServingIdentityMismatch(ValueError):
    """The provider returned an unapproved model or serving identity."""


@dataclass(frozen=True)
class Price:
    input_microusd_per_million: int
    output_microusd_per_million: int
    max_billable_input_tokens: int
    max_billable_output_tokens: int

    def __post_init__(self):
        if (any(type(value) is not int or not 0 <= value <= 10**9 for value in vars(self).values())
                or not self.max_billable_input_tokens or not self.max_billable_output_tokens):
            raise ValueError("Unsupported rate configuration")

    def cost(self, input_tokens, output_tokens):
        scale = 1_000_000
        return (input_tokens * self.input_microusd_per_million + output_tokens * self.output_microusd_per_million
                + scale - 1) // scale

    @property
    def maximum(self):
        return self.cost(self.max_billable_input_tokens, self.max_billable_output_tokens)


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider_id: Provider
    model_id: str = Field(pattern=r"^[a-zA-Z0-9_.:/-]{1,120}$")
    status: Literal["candidate", "approved", "disabled", "deprecated"] = "candidate"
    modes: frozenset[Funding]
    revision: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,48}$")
    expires_at: datetime
    disclosure: str = Field(min_length=1, max_length=450)
    supports_tools: bool = False
    max_input_tokens: int = Field(ge=1, le=1_000_000)
    max_output_tokens: int = Field(ge=1, le=20_000)
    upstream: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.-]{1,80}$")
    serving_name: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_. -]{1,80}$")
    priority: int = Field(default=100, ge=0, le=1000)
    tariff: Literal["unknown", "verified_zero", "verified_paid"] = "unknown"
    allow_paid_fallback: bool = False
    no_billable_overflow: bool = False
    quota_scope: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    requests_per_minute: int = Field(default=0, ge=0, le=1_000_000)
    tokens_per_minute: int = Field(default=0, ge=0, le=10**9)
    requests_per_day: int = Field(default=0, ge=0, le=10**9)
    tokens_per_day: int = Field(default=0, ge=0, le=10**15)
    requests_per_month: int = Field(default=0, ge=0, le=10**9)
    tokens_per_month: int = Field(default=0, ge=0, le=10**15)
    model_requests_per_day: int = Field(default=0, ge=0, le=10**9)
    model_tokens_per_day: int = Field(default=0, ge=0, le=10**15)

    @property
    def key(self) -> str:
        return f"{self.provider_id}:{self.model_id}"

    @property
    def consent_revision(self) -> str:
        fields = ("v1", self.provider_id, self.model_id, self.revision,
                  self.upstream if self.provider_id == "openrouter" else None,
                  self.serving_name, self.disclosure)
        return "v1:" + sha256(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    def eligible(self, funding: Funding) -> bool:
        if self.status != "approved" or self.expires_at.tzinfo is None or self.expires_at <= datetime.now(timezone.utc):
            return False
        if funding not in self.modes:
            return False
        if self.provider_id == "openrouter" and not (self.upstream and self.serving_name):
            return False
        if funding == "hosted_free":
            priced = self.tariff == "verified_paid" or self.tariff == "verified_zero" and self.no_billable_overflow
            required = self.max_input_tokens + self.max_output_tokens
            feasible = all(limit == 0 or required <= limit for limit in (
                self.tokens_per_minute, self.tokens_per_day, self.tokens_per_month, self.model_tokens_per_day,
            ))
            return priced and feasible and bool(self.quota_scope and self.requests_per_minute and self.tokens_per_minute
                                   and self.requests_per_day and self.tokens_per_day)
        return True

    def public(self, funding: Funding) -> dict:
        return {"provider_id": self.provider_id, "model_id": self.model_id, "funding_mode": funding,
                "tools": self.supports_tools, "disclosure": self.disclosure,
                 "upstream": self.serving_name, "protocol": "openai_chat",
                 **({"consent_revision": self.consent_revision} if funding == "byok" else {})}


def hosted_price(settings, model, route=None):
    if route and route.tariff == "verified_zero" and route.no_billable_overflow:
        return Price(0, 0, route.max_input_tokens, route.max_output_tokens), ()
    if route and route.tariff != "verified_paid":
        raise ValueError("Unsupported hosted tariff")
    price = Price(**settings.hosted_model_rates[route.key if route else model])
    if route and (price.max_billable_input_tokens, price.max_billable_output_tokens) != (
        route.max_input_tokens, route.max_output_tokens,
    ):
        raise ValueError("Price does not match route limits")
    limits = (settings.hosted_run_budget_microusd, settings.hosted_workspace_month_budget_microusd,
              settings.hosted_global_month_budget_microusd)
    if not price.maximum or not all(0 < limit <= 10**15 for limit in limits):
        raise ValueError("Unsupported hosted rates or budgets")
    return price, limits


def _hosted_configured(settings, route):
    if not settings.hosted_provider_keys.get(route.provider_id):
        return False
    try:
        price, limits = hosted_price(settings, route.model_id, route)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return not limits or price.maximum <= min(limits)


def approved_routes(settings, funding: Funding) -> list[Route]:
    """Only explicit operator clearance records are eligible; the default catalogue is empty."""
    routes = {}
    duplicates = set()
    for raw in getattr(settings, "provider_routes", ()):
        try:
            route = Route.model_validate(raw)
        except (TypeError, ValueError):
            continue
        if route.key in routes:
            duplicates.add(route.key)
        routes[route.key] = route
    return sorted((r for key, r in routes.items() if key not in duplicates and r.eligible(funding)
                   and (funding != "hosted_free" or _hosted_configured(settings, r))),
                  key=lambda route: (route.priority, route.key))


@dataclass(frozen=True)
class ChatAdapter:
    provider: str
    endpoint: str
    upstream: str | None = None
    serving_name: str | None = None

    def payload(self, request: ModelRequest) -> dict:
        body = dict(request)
        if self.provider == "legacy":
            return body
        if "max_tokens" in body:
            body["max_completion_tokens"] = body.pop("max_tokens")
        if body.get("tools"):
            body["parallel_tool_calls"] = False
        if self.provider == "openrouter":
            body["provider"] = {
                "only": [self.upstream], "allow_fallbacks": False,
                "require_parameters": True, "data_collection": "deny",
            }
        return body

    def validate_identity(self, result: dict, model: str) -> None:
        if self.provider == "legacy":
            return
        reported = result.get("model")
        # OpenAI adds a date to some model aliases; require an exact match for
        # the other providers. Gate revisions on actual serving evidence.
        dated = self.provider == "openai" and isinstance(reported, str) and re.fullmatch(
            re.escape(model) + r"-\d{4}-\d{2}-\d{2}", reported)
        if reported != model and not dated:
            raise ServingIdentityMismatch("Unexpected serving model")
        if self.provider == "openrouter":
            provider = result.get("provider")
            if not isinstance(provider, str) or provider.casefold() != (self.serving_name or "").casefold():
                raise ServingIdentityMismatch("Unexpected gateway upstream")


def adapter_for(route: Route) -> ChatAdapter:
    return ChatAdapter(route.provider_id, ENDPOINTS[route.provider_id], route.upstream, route.serving_name)
