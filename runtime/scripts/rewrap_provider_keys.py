"""Rewrap existing secrets with the current runtime key. Prints counts only."""

import asyncio
from pathlib import Path
import sys

# The script runs from runtime/ without installing the application as a package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncpg

from app.config import get_settings
from app.provider_connections import CredentialScope, VAULT_LOCK, decrypt_key, encrypt_key


async def rewrap_batch(conn, settings, size=32):
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", VAULT_LOCK)
        rows = await conn.fetch(
            """SELECT * FROM runtime.provider_connections
               WHERE state='active' AND key_version<>$1 ORDER BY id LIMIT $2 FOR UPDATE""",
            settings.byok_key_version, size,
        )
        for row in rows:
            scope = CredentialScope(str(row["workspace_id"]), str(row["owner_id"]), row["provider_id"],
                                    str(row["id"]), row["generation"])
            key = decrypt_key(settings, scope, row)
            sealed, nonce, version = encrypt_key(settings, scope, key)
            await conn.execute(
                "UPDATE runtime.provider_connections SET ciphertext=$2,nonce=$3,key_version=$4 WHERE id=$1",
                row["id"], sealed, nonce, version,
            )
    return len(rows)


async def main():
    settings = get_settings()
    if not settings.database_url:
        raise SystemExit("DATABASE_URL is required")
    conn = await asyncpg.connect(settings.database_url)
    total = 0
    try:
        while batch := await rewrap_batch(conn, settings):
            total += batch
    except Exception:
        raise SystemExit(f"Provider key rewrap stopped after {total} committed rows. Review configured key versions.") from None
    finally:
        await conn.close()
    print(f"Rewrapped {total} provider connections.")


if __name__ == "__main__":
    asyncio.run(main())
