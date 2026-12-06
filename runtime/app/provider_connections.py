"""Workspace-owned AES-GCM credential vault and bounded metadata-only tests."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from uuid import UUID, uuid4

import asyncpg
import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .config import get_settings
from .model_requests import ProviderUnavailable
from .providers import CHECK_PATHS, ENDPOINTS, approved_routes


router = APIRouter()
VAULT_LOCK = 0x4C454749424C4512
_METADATA = "id,provider_id,generation,state,created_at,rotated_at,checked_at,check_status"
_active_handoffs = 0


@dataclass(frozen=True)
class CredentialScope:
    workspace: str
    owner: str
    provider: str
    connection: str
    generation: int

    def aad(self) -> bytes:
        return json.dumps(["legible-provider-key-v1", self.workspace, self.owner, self.provider,
                           self.connection, self.generation], separators=(",", ":")).encode()


def _cipher(settings, version):
    try:
        raw = bytes.fromhex(settings.byok_keyring[version])
        if len(raw) != 32:
            raise ValueError
        return AESGCM(raw)
    except (KeyError, ValueError, TypeError):
        raise ProviderUnavailable("Provider credential storage is unavailable.") from None


def encrypt_key(settings, scope, secret):
    version = settings.byok_key_version
    nonce = os.urandom(12)
    return _cipher(settings, version).encrypt(nonce, secret.encode(), scope.aad()), nonce, version


def decrypt_key(settings, scope, row):
    try:
        return _cipher(settings, row["key_version"]).decrypt(
            row["nonce"], row["ciphertext"], scope.aad(),
        ).decode()
    except (InvalidTag, ValueError, TypeError):
        raise ProviderUnavailable("Provider credential storage is unavailable.") from None


async def active_connection(conn, ws, actor, connection, provider=None, generation=None):
    row = await conn.fetchrow(
        """SELECT * FROM runtime.provider_connections
           WHERE id=$1 AND workspace_id=$2::uuid AND owner_id=$3::uuid AND state='active' FOR SHARE""",
        connection, ws, actor,
    )
    if row is None or (provider and provider != row["provider_id"]) or (
        generation is not None and generation != row["generation"]
    ):
        raise ProviderUnavailable("Connection is missing, replaced or revoked. Reconnect and start a new run.")
    return row


@asynccontextmanager
async def credential_handoff(settings, scope, check=None):
    # A slow upstream must not consume the normal runtime pool used for leases,
    # approvals, or credential mutations. Admission bounds these extra sockets.
    global _active_handoffs
    if not settings.database_url or _active_handoffs >= settings.max_active_runs:
        raise ProviderUnavailable("Provider credential handoff is temporarily unavailable.")
    _active_handoffs += 1
    conn = None
    try:
        conn = await asyncpg.connect(settings.database_url, timeout=5)
        async with conn.transaction():
            row = await active_connection(conn, scope.workspace, scope.owner, UUID(scope.connection),
                                          scope.provider, scope.generation)
            if check is not None:
                await check(conn)
            yield decrypt_key(settings, scope, row)
    finally:
        if conn is not None:
            conn.terminate()
        _active_handoffs -= 1


def public_connection(row):
    return {key: value.isoformat() if isinstance(value, datetime) else str(value) if isinstance(value, UUID) else value
            for key, value in dict(row).items() if key in _METADATA.split(",")}


def _reply(body, status=200):
    return JSONResponse(body, status, headers={"Cache-Control": "private, no-store"})


async def _consume_grant(conn, claims):
    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", VAULT_LOCK)
    await conn.execute("""DELETE FROM runtime.provider_mutation_grants WHERE nonce IN (
                         SELECT nonce FROM runtime.provider_mutation_grants WHERE expires_at<clock_timestamp() LIMIT 64)""")
    if not await conn.fetchval(
        "INSERT INTO runtime.provider_mutation_grants VALUES ($1,$2) ON CONFLICT DO NOTHING RETURNING true",
        claims["jti"], datetime.fromtimestamp(claims["exp"], timezone.utc),
    ):
        raise HTTPException(409, "Provider operation already used")


async def _audit(conn, connection, claims, action, outcome):
    await conn.execute(
        """INSERT INTO runtime.provider_connection_events(connection_id,workspace_id,actor,action,outcome)
           VALUES ($1,$2::uuid,$3::uuid,$4,$5)""", connection, claims["ws"], claims["sub"], action, outcome,
    )


@router.get("/provider-catalog")
async def catalogue():
    settings = get_settings()
    modes = ("hosted_free", "byok") if settings.byok_enabled else ("hosted_free",)
    return _reply({"routes": [route.public(mode) for mode in modes for route in approved_routes(settings, mode)]})


@router.get("/provider-connections")
async def list_connections(request: Request):
    from .runs import _claims_from_request, _require_pool
    claims = _claims_from_request(request, purpose="providers:list")
    async with (await _require_pool()).acquire() as conn:
        rows = await conn.fetch(
            f"SELECT {_METADATA} FROM runtime.provider_connections WHERE workspace_id=$1::uuid AND owner_id=$2::uuid AND state='active'",
            claims["ws"], claims["sub"],
        )
    return _reply({"connections": [public_connection(row) for row in rows]})


@router.post("/provider-connections")
async def connect_provider(request: Request):
    from .runs import _claims_from_request, _read_bounded_json, _require_pool
    claims = _claims_from_request(request, purpose="providers:save")
    settings = get_settings()
    provider = claims.get("provider")
    if not settings.byok_enabled or not any(r.provider_id == provider for r in approved_routes(settings, "byok")):
        return _reply({"code": "provider_unavailable"}, 503)
    try:
        data = await _read_bounded_json(request, 4096)
        secret = data["api_key"]
        if set(data) != {"api_key"} or not isinstance(secret, str) or not 8 <= len(secret) <= 1024 or any(
            not 33 <= ord(char) <= 126 for char in secret
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError):
        return _reply({"code": "invalid_connection"}, 422)
    try:
        async with (await _require_pool()).acquire() as conn:
            async with conn.transaction():
                await _consume_grant(conn, claims)
                previous = await conn.fetchrow(
                    """SELECT id,generation,owner_id FROM runtime.provider_connections
                       WHERE workspace_id=$1::uuid AND provider_id=$2 AND state='active' FOR UPDATE NOWAIT""",
                    claims["ws"], provider,
                )
                if previous and str(previous["owner_id"]) != claims["sub"]:
                    return _reply({"code": "connection_missing"}, 404)
                connection = previous["id"] if previous else uuid4()
                generation = previous["generation"] + 1 if previous else 1
                scope = CredentialScope(claims["ws"], claims["sub"], provider, str(connection), generation)
                sealed, nonce, version = encrypt_key(settings, scope, secret)
                row = await conn.fetchrow(
                    f"""INSERT INTO runtime.provider_connections
                        (id,workspace_id,owner_id,provider_id,generation,state,ciphertext,nonce,key_version)
                        VALUES ($1,$2::uuid,$3::uuid,$4,$5,'active',$6,$7,$8)
                        ON CONFLICT (id) DO UPDATE SET generation=excluded.generation, ciphertext=excluded.ciphertext,
                          nonce=excluded.nonce,key_version=excluded.key_version,rotated_at=clock_timestamp(),
                          checked_at=NULL,check_status=NULL RETURNING {_METADATA}""",
                    connection, claims["ws"], claims["sub"], provider, generation, sealed, nonce, version,
                )
                await _audit(conn, connection, claims, "replace" if previous else "connect", "saved")
        return _reply(public_connection(row))
    except ProviderUnavailable:
        return _reply({"code": "credential_store_unavailable"}, 503)
    except asyncpg.LockNotAvailableError:
        return _reply({"code": "connection_busy"}, 409)


@router.delete("/provider-connections/{connection}")
async def revoke_provider(connection: UUID, request: Request):
    from .runs import _claims_from_request, _require_pool
    claims = _claims_from_request(request, purpose="providers:revoke")
    if claims.get("connection") != str(connection):
        return _reply({"code": "connection_missing"}, 404)
    try:
        async with (await _require_pool()).acquire() as conn:
            async with conn.transaction():
                await _consume_grant(conn, claims)
                owned = await conn.fetchval(
                    """SELECT id FROM runtime.provider_connections
                       WHERE id=$1 AND workspace_id=$2::uuid AND owner_id=$3::uuid AND state='active'
                       FOR UPDATE NOWAIT""", connection, claims["ws"], claims["sub"],
                )
                if owned:
                    await conn.execute(
                        """UPDATE runtime.provider_connections SET state='revoked', generation=generation+1,
                                  ciphertext=NULL, nonce=NULL, key_version=NULL WHERE id=$1""", owned,
                    )
                    await _audit(conn, connection, claims, "revoke", "revoked")
    except asyncpg.LockNotAvailableError:
        return _reply({"code": "connection_busy"}, 409)
    return _reply({"status": "disconnected"})


@router.post("/provider-connections/{connection}/test")
async def test_provider_connection(connection: UUID, request: Request):
    from .runs import _claims_from_request, _require_pool
    claims = _claims_from_request(request, purpose="providers:test")
    if claims.get("connection") != str(connection):
        return _reply({"code": "connection_missing"}, 404)
    settings = get_settings()
    pool = await _require_pool()
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await _consume_grant(conn, claims)
                row = await active_connection(conn, claims["ws"], claims["sub"], connection)
                provider, generation = row["provider_id"], row["generation"]
                if not settings.byok_enabled or not any(r.provider_id == provider for r in approved_routes(settings, "byok")):
                    return _reply({"code": "provider_unavailable"}, 503)
                scope = CredentialScope(claims["ws"], claims["sub"], provider, str(connection), generation)
    except ProviderUnavailable:
        return _reply({"code": "connection_unavailable"}, 404)
    status = "unavailable"
    try:
        async with asyncio.timeout(5):
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                async with credential_handoff(settings, scope) as secret:
                    async with client.stream("GET", ENDPOINTS[provider] + CHECK_PATHS[provider],
                                             headers={"Authorization": f"Bearer {secret}"}, follow_redirects=False) as reply:
                        if reply.is_success:
                            status = "connected"
                        elif reply.status_code in (401, 403):
                            status = "invalid"
                        elif reply.status_code == 429:
                            status = "rate_limited"
    except ProviderUnavailable:
        return _reply({"code": "connection_unavailable"}, 409)
    except (httpx.RequestError, TimeoutError):
        pass
    async with pool.acquire() as conn:
        async with conn.transaction():
            updated = await conn.fetchval(
                """UPDATE runtime.provider_connections SET check_status=$3,checked_at=clock_timestamp()
                   WHERE id=$1 AND generation=$2 AND state='active' RETURNING true""", connection, generation, status,
            )
            if not updated:
                return _reply({"code": "connection_unavailable"}, 409)
            await _audit(conn, connection, claims, "test", status)
    return _reply({"status": status})
