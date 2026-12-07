"""Pin admitted selections and revalidate eligibility and key generation at dispatch."""

from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from typing import Annotated
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .hosted_budget import reserve_attempt
from .model_requests import DispatchTarget, ProviderRateLimited, ProviderUnavailable
from .provider_connections import CredentialScope, active_connection, credential_handoff
from .provider_cooldowns import active_cooldown, cooldown_scope, record_cooldown
from .providers import Funding, Provider, Route, adapter_for, approved_routes

ConsentRevisions = dict[
    Annotated[str, Field(pattern=r"^(openai|groq|openrouter):[A-Za-z0-9_.:/-]{1,120}$")],
    Annotated[str, Field(pattern=r"^v1:[a-f0-9]{64}$")],
]


class ModelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: Provider | None = None
    model_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:/-]{1,120}$")
    connection_id: UUID | None = None
    connection_generation: int | None = Field(default=None, strict=True, ge=1, le=2**31 - 1)
    consent_revisions: ConsentRevisions | None = Field(default=None, max_length=41)


class PinnedRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    provider_id: Provider
    model_id: str
    revision: str
    upstream: str | None
    serving_name: str | None
    max_input_tokens: int
    max_output_tokens: int

    @classmethod
    def from_route(cls, route: Route):
        return cls(**{key: getattr(route, key) for key in cls.model_fields})


class RunInference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Funding
    routes: list[PinnedRoute] = Field(min_length=1, max_length=2)
    connection: UUID | None = None
    generation: int | None = None
    overrides: list[PinnedRoute] = Field(default_factory=list, max_length=40)
    secondary_only: bool = False
    consent_revisions: ConsentRevisions | None = Field(default=None, max_length=41)

    def public(self):
        return {"funding_mode": self.mode, "routes": [
            {"provider_id": route.provider_id, "model_id": route.model_id, "revision": route.revision,
             "upstream": route.serving_name, "protocol": "openai_chat"} for route in self.routes
        ], "model_overrides": [
            {"provider_id": route.provider_id, "model_id": route.model_id} for route in self.overrides
        ]}


inference_binding: ContextVar[RunInference | None] = ContextVar("inference_binding", default=None)


def funding_authorized(claims: dict, mode: Funding) -> bool:
    modes = claims.get("funding_modes", ["hosted_free"])
    return (isinstance(modes, list)
            and all(value in ("hosted_free", "byok") for value in modes)
            and mode in modes)


def _fallback_allowed(route: Route) -> bool:
    return route.tariff == "verified_zero" or route.allow_paid_fallback


async def pin_selection(conn, settings, claims, mode: Funding, selection, *, tools: bool, overrides=()):
    if mode == "byok" and not getattr(settings, "byok_enabled", False):
        raise ProviderUnavailable("BYOK is unavailable for this workspace.")
    available = [r for r in approved_routes(settings, mode) if r.supports_tools or not tools]
    if selection and (selection.provider_id is None or selection.model_id is None):
        raise ProviderUnavailable("Choose a provider and a supported model.")
    permitted = {route.key: route for route in available}
    if selection:
        available = [r for r in available if r.provider_id == selection.provider_id and r.model_id == selection.model_id]
    if not available:
        raise ProviderUnavailable("No approved model supports this workflow and funding mode.")
    overrides = list(dict.fromkeys(overrides))
    if overrides and (not selection or len(overrides) > 40 or any(
        key not in permitted or permitted[key].provider_id != selection.provider_id for key in overrides
    )):
        raise ProviderUnavailable("Confirm an explicit workflow model and rebind older model preferences to that provider.")
    extra = [PinnedRoute.from_route(permitted[key]) for key in overrides if key != available[0].key]
    if mode == "byok":
        if not selection or selection.connection_id is None or selection.connection_generation is None:
            raise ProviderUnavailable("Refresh and confirm the active connection before starting a BYOK run.")
        primary = available[0]
        receipts = {key: permitted[key].consent_revision for key in [primary.key, *overrides]}
        if selection.consent_revisions != receipts:
            raise ProviderUnavailable("Refresh and confirm the current provider disclosure before starting a BYOK run.")
        row = await active_connection(conn, claims["ws"], claims["sub"], selection.connection_id,
                                      selection.provider_id, selection.connection_generation)
        return RunInference(mode=mode, routes=[PinnedRoute.from_route(primary)],
                            connection=row["id"], generation=row["generation"], overrides=extra,
                            consent_revisions=receipts)
    if selection and any(value is not None for value in (
        selection.connection_id, selection.connection_generation, selection.consent_revisions,
    )):
        raise ProviderUnavailable("Legible-funded runs do not accept user connection or consent fields.")
    # Hosted Auto can change between stateless compatible Wave A chat routes.
    # Explicit selection and BYOK always pin just one route.
    secondary = None if selection else next((r for r in available[1:] if _fallback_allowed(r)), None)
    routes = [available[0]] + ([secondary] if secondary else [])
    return RunInference(mode=mode, routes=[PinnedRoute.from_route(r) for r in routes],
                        overrides=extra)


async def playable_binding(conn, settings, binding: RunInference) -> RunInference:
    configured = {route.key: route for route in approved_routes(settings, binding.mode)}

    async def deadline(pinned):
        route = configured.get(f"{pinned.provider_id}:{pinned.model_id}")
        if route is None or PinnedRoute.from_route(route) != pinned:
            raise ProviderUnavailable("The pinned provider route is unavailable.")
        return await active_cooldown(conn, _cooldown_key(binding, route))

    primary = await deadline(binding.routes[0])
    if primary is not None:
        if len(binding.routes) == 2 and await deadline(binding.routes[1]) is None:
            return binding.model_copy(update={"routes": binding.routes[1:], "secondary_only": True})
        raise ProviderRateLimited(primary)
    for override in binding.overrides:
        retry_at = await deadline(override)
        if retry_at is not None:
            raise ProviderRateLimited(retry_at)
    return binding


async def hosted_routes_available(conn, settings):
    for route in approved_routes(settings, "hosted_free"):
        if await active_cooldown(conn, cooldown_scope("hosted_free", route)) is None:
            return True
    return False


@dataclass(frozen=True)
class BYOKAttempt:
    pool: object
    id: UUID
    input_ceiling: int
    output_ceiling: int
    scope: CredentialScope

    async def mark_unsent(self):
        await self.pool.execute(
            "UPDATE runtime.byok_model_attempts SET outcome='not_dispatched' WHERE id=$1", self.id,
        )

    async def settle(self, usage):
        if not isinstance(usage, dict):
            return
        counts = tuple(value if type(value) is int and 0 <= value <= 2**31 - 1 else None
                       for value in (usage.get("prompt_tokens"), usage.get("completion_tokens")))
        overflow = any(type(value) is int and value > bound for value, bound in zip(
            (usage.get("prompt_tokens"), usage.get("completion_tokens")), (self.input_ceiling, self.output_ceiling),
        ))
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE runtime.byok_model_attempts SET input_tokens=$2,output_tokens=$3,outcome=$4
                   WHERE id=$1 AND outcome='usage_unknown'""",
                self.id, *counts, "limit_exceeded" if overflow else "reported" if None not in counts else "usage_unknown",
            )
        if overflow:
            raise ProviderUnavailable("This provider reported usage beyond the approved model limits.")


def dispatch_targets(pool, run_id, owner, binding: RunInference):
    settings = get_settings()
    configured = {route.key: route for route in approved_routes(settings, binding.mode)}
    targets = []
    for index, pinned in enumerate(binding.routes + binding.overrides):
        override = index >= len(binding.routes)
        route = configured.get(f"{pinned.provider_id}:{pinned.model_id}")
        if route is not None and PinnedRoute.from_route(route) != pinned:
            route = None
        if route is None:
            # Never turn a disabled explicit/pinned primary into a different route.
            if index == 0:
                return ()
            continue
        secondary = binding.mode == "hosted_free" and not override and (index == 1 or binding.secondary_only)
        if secondary and not _fallback_allowed(route):
            continue
        targets.append(DispatchTarget(
            route.model_id, adapter_for(route), route.max_input_tokens, route.max_output_tokens,
            _authority(pool, run_id, owner, binding, route, secondary=secondary), override=override,
            handoff=_byok_handoff(run_id, owner, binding, route) if binding.mode == "byok" else None,
            record_rate_limit=partial(record_cooldown, pool, _cooldown_key(binding, route)),
        ))
    return tuple(targets)


_OWNED_RUN = """SELECT workspace_id,user_id FROM runtime.runs WHERE id=$1 AND worker_id=$2
                AND lease_until>clock_timestamp() AND status='running'"""


def _cooldown_key(binding, route):
    return cooldown_scope(binding.mode, route, binding.connection, binding.generation)


async def _require_no_cooldown(database, key):
    retry_at = await active_cooldown(database, key)
    if retry_at is not None:
        raise ProviderRateLimited(retry_at)


def _require_confirmed_route(settings, binding, route, *, secondary=False):
    if route not in approved_routes(settings, binding.mode) or secondary and not _fallback_allowed(route):
        raise ProviderUnavailable("The pinned provider route is unavailable.")
    if binding.consent_revisions is not None and binding.consent_revisions.get(route.key) != route.consent_revision:
        raise ProviderUnavailable("Refresh and confirm the current provider disclosure before starting a BYOK run.")


def _byok_handoff(run_id, owner, binding, route):
    @asynccontextmanager
    async def handoff(attempt):
        async def check(conn):
            if not await conn.fetchrow(_OWNED_RUN, run_id, owner):
                raise ProviderUnavailable("The run no longer owns permission to call the model.")
            await _require_no_cooldown(conn, _cooldown_key(binding, route))
            settings = get_settings()
            if not settings.byok_enabled:
                raise ProviderUnavailable("The pinned BYOK connection is unavailable.")
            _require_confirmed_route(settings, binding, route)

        started = False
        try:
            async with credential_handoff(get_settings(), attempt.scope, check) as secret:
                started = True
                yield secret
        except ProviderUnavailable:
            if not started:
                await attempt.mark_unsent()
            raise

    return handoff


def _authority(pool, run_id, owner, binding, route, *, secondary=False):
    async def authorize(max_tokens):
        settings = get_settings()
        _require_confirmed_route(settings, binding, route, secondary=secondary)
        await _require_no_cooldown(pool, _cooldown_key(binding, route))
        if binding.mode == "hosted_free":
            secret = settings.hosted_provider_keys.get(route.provider_id)
            if not secret:
                raise ProviderUnavailable("The Legible model connection is unavailable.")
            hold = await reserve_attempt(pool, settings, run_id, owner, route.model_id, max_tokens, route=route)
            return secret, hold
        if not settings.byok_enabled or binding.connection is None or binding.generation is None:
            raise ProviderUnavailable("The pinned BYOK connection is unavailable.")
        async with pool.acquire() as conn:
            async with conn.transaction():
                run = await conn.fetchrow(_OWNED_RUN + " FOR UPDATE", run_id, owner)
                if run is None:
                    raise ProviderUnavailable("The run no longer owns permission to call the model.")
                ws, actor = str(run["workspace_id"]), str(run["user_id"])
                await active_connection(conn, ws, actor, binding.connection, route.provider_id, binding.generation)
                if await conn.fetchval("SELECT count(*) FROM runtime.byok_model_attempts WHERE run_id=$1", run_id) >= 64:
                    raise ProviderUnavailable("This run reached its BYOK model-call limit.")
                scope = CredentialScope(ws, actor, route.provider_id, str(binding.connection), binding.generation)
                attempt = uuid4()
                await conn.execute(
                    """INSERT INTO runtime.byok_model_attempts (id,run_id,provider_id,model_id,revision,reserved_tokens)
                       VALUES ($1,$2,$3,$4,$5,$6)""",
                    attempt, run_id, route.provider_id, route.model_id, route.revision,
                    route.max_input_tokens + route.max_output_tokens,
                )
        return None, BYOKAttempt(pool, attempt, route.max_input_tokens, route.max_output_tokens, scope)
    return authorize
