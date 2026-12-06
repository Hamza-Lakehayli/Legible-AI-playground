"""Provider retry windows. Scope IDs are internal and never exposed to clients."""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import re


def retry_deadline(value: str | None, now: datetime) -> datetime:
    minimum = now + timedelta(seconds=1)
    value = (value or "").strip()
    if re.fullmatch(r"[0-9]+", value):
        seconds = value.lstrip("0") or "0"
        try:
            if len(seconds) <= 12:
                return max(minimum, now + timedelta(seconds=int(seconds)))
        except OverflowError:
            pass
        return datetime.max.replace(tzinfo=timezone.utc)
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
    return await database.fetchval(
        """SELECT retry_at FROM runtime.provider_cooldowns
           WHERE (funding_mode,provider_id,scope)=($1,$2,$3) AND retry_at>clock_timestamp()""",
        *scope,
    )


async def record_cooldown(database, scope, retry_after):
    now = await database.fetchval("SELECT clock_timestamp()")
    await database.execute(
        """DELETE FROM runtime.provider_cooldowns WHERE (funding_mode,provider_id,scope) IN (
               SELECT funding_mode,provider_id,scope FROM runtime.provider_cooldowns
               WHERE retry_at<=clock_timestamp() ORDER BY retry_at LIMIT 64 FOR UPDATE SKIP LOCKED
           )""",
    )
    return await database.fetchval(
        """INSERT INTO runtime.provider_cooldowns AS prior VALUES ($1,$2,$3,$4)
           ON CONFLICT (funding_mode,provider_id,scope) DO UPDATE
           SET retry_at=greatest(prior.retry_at,excluded.retry_at) RETURNING retry_at""",
        *scope, retry_deadline(retry_after, now),
    )
