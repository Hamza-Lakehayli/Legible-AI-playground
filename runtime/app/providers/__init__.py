"""Wave A catalogue and a shared OpenAI Chat transport; no caller-owned URLs."""

from dataclasses import dataclass
from datetime import datetime, timezone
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

    def eligible(self, funding: Funding) -> bool:
        if self.status != "approved" or self.expires_at.tzinfo is None or self.expires_at <= datetime.now(timezone.utc):
            return False
        if funding not in self.modes:
            return False
        if self.provider_id == "openrouter" and not (self.upstream and self.serving_name):
            return False
        if funding == "hosted_free":
            priced = self.tariff == "verified_paid" or self.tariff == "verified_zero" and self.no_billable_overflow
            return priced and bool(self.quota_scope and self.requests_per_minute and self.tokens_per_minute
                                   and self.requests_per_day and self.tokens_per_day)
        return True

    def public(self, funding: Funding) -> dict:
        return {"provider_id": self.provider_id, "model_id": self.model_id, "funding_mode": funding,
                "tools": self.supports_tools, "disclosure": self.disclosure,
                "upstream": self.serving_name, "protocol": "openai_chat"}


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
    return sorted((r for key, r in routes.items() if key not in duplicates and r.eligible(funding)),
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
            raise ValueError("Unexpected serving model")
        if self.provider == "openrouter":
            provider = result.get("provider")
            if not isinstance(provider, str) or provider.casefold() != (self.serving_name or "").casefold():
                raise ValueError("Unexpected gateway upstream")


def adapter_for(route: Route) -> ChatAdapter:
    return ChatAdapter(route.provider_id, ENDPOINTS[route.provider_id], route.upstream, route.serving_name)
