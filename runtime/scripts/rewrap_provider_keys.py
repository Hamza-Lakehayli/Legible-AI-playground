"""Rewrap existing secrets with the current runtime key. Prints counts only."""

import asyncio
from pathlib import Path
import sys

# The script runs from runtime/ without installing the application as a package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncpg

from app.config import get_settings
from app.provider_connections import CredentialScope, _cipher, decrypt_key, encrypt_key


async def rewrap_batch(conn, settings, size=32):
    async with conn.transaction():
        rows = await conn.fetch(
            """SELECT * FROM runtime.provider_connections
               WHERE state='active' AND key_version<>$1 ORDER BY id LIMIT $2 FOR UPDATE SKIP LOCKED""",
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


async def run_rewrap(conn, settings):
    total = 0
    try:
        _cipher(settings, settings.byok_key_version)
        while batch := await rewrap_batch(conn, settings):
            total += batch
        remaining = await conn.fetchval(
            """SELECT count(*) FROM runtime.provider_connections WHERE state='active' AND key_version<>$1""",
            settings.byok_key_version,
        )
    except Exception:
        print(f"Provider key rewrap stopped after {total} committed rows. Review the database and key configuration.",
              file=sys.stderr)
        return 1
    if remaining:
        print(f"Rewrapped {total} provider connections; {remaining} still need rotation. Retry before retiring old keys.",
              file=sys.stderr)
        return 2
    print(f"Rewrapped {total} provider connections.")
    return 0


async def main():
    settings = get_settings()
    if not settings.database_url:
        raise SystemExit("DATABASE_URL is required")
    try:
        conn = await asyncpg.connect(settings.database_url)
    except Exception:
        raise SystemExit("Could not connect to the provider vault database.") from None
    try:
        return await run_rewrap(conn, settings)
    finally:
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
