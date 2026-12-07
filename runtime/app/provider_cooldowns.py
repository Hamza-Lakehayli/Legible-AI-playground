"""Provider retry windows. Scope IDs are internal and never exposed to clients."""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import re
from typing import Literal


def retry_deadline(value: str | None, now: datetime) -> datetime | Literal["indefinite"]:
    minimum = now + timedelta(seconds=1)
    value = (value or "").strip()
    if re.fullmatch(r"[0-9]+", value):
        seconds = value.lstrip("0") or "0"
        try:
            if len(seconds) <= 12:
                return max(minimum, now + timedelta(seconds=int(seconds)))
        except OverflowError:
            pass
        return "indefinite"
    if value and len(value) <= 80:
        try:
            parsed = parsedate_to_datetime(value)
            return max(minimum, parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(timezone.utc))
        except (ValueError, TypeError, OverflowError):
            pass
    return now + timedelta(seconds=60)


def cooldown_scope(mode, route, connection=None, generation=None):
    scope = f"{connection}:{generation}" if mode == "byok" else route.quota_scope
    return mode, route.provider_id, scope


async def active_cooldown(database, scope):
    row = await database.fetchrow(
        """SELECT CASE WHEN retry_at < 'infinity'::timestamptz THEN retry_at END AS deadline
           FROM runtime.provider_cooldowns
           WHERE (funding_mode,provider_id,scope)=($1,$2,$3) AND retry_at>clock_timestamp()""",
        *scope,
    )
    return None if row is None else row["deadline"] or "indefinite"


async def lock_hosted_cooldown(conn, scope):
    key = sha256(("\0".join(("legible.hosted.cooldown.v1", *scope))).encode()).digest()
    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", int.from_bytes(key[:8], "big", signed=True))


async def record_cooldown(pool, scope, retry_after):
    # Cleanup is its own transaction; keep row cleanup outside the account lock.
    await pool.execute(
        """DELETE FROM runtime.provider_cooldowns WHERE (funding_mode,provider_id,scope) IN (
               SELECT funding_mode,provider_id,scope FROM runtime.provider_cooldowns
               WHERE retry_at<=clock_timestamp() ORDER BY retry_at LIMIT 64 FOR UPDATE SKIP LOCKED
           )""",
    )
    async with pool.acquire() as conn:
        async with conn.transaction():
            if scope[0] == "hosted_free":
                await lock_hosted_cooldown(conn, scope)
            now = await conn.fetchval("SELECT clock_timestamp()")
            deadline = retry_deadline(retry_after, now)
            stored = await conn.fetchval(
                """INSERT INTO runtime.provider_cooldowns AS prior
                   VALUES ($1,$2,$3,coalesce($4::timestamptz,'infinity'::timestamptz))
                   ON CONFLICT (funding_mode,provider_id,scope) DO UPDATE
                   SET retry_at=greatest(prior.retry_at,excluded.retry_at)
                   RETURNING CASE WHEN retry_at < 'infinity'::timestamptz THEN retry_at END""",
                *scope, None if deadline == "indefinite" else deadline,
            )
    return stored or "indefinite"
