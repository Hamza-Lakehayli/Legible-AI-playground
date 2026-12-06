import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from migrate import apply_migrations


def test_migration_rollback_and_retries(tmp_path):
    url = os.environ.get("LEGIBLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("A disposable legible_test database is required")
    assert urlsplit(url).path == "/legible_test"
    name = f"migration_fixture_{uuid4().hex}"
    path = tmp_path / f"{name}.sql"
    path.write_text(f"CREATE TABLE runtime.{name} (id integer);", encoding="utf-8")

    class FailLedgerInsert:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        async def execute(self, query, *args):
            if query.startswith("INSERT INTO runtime.schema_migrations"):
                raise RuntimeError("interrupted before ledger insert")
            return await self.conn.execute(query, *args)

    async def scenario():
        first = await asyncpg.connect(url)
        second = await asyncpg.connect(url)
        try:
            with pytest.raises(RuntimeError, match="interrupted"):
                await apply_migrations(FailLedgerInsert(first), tmp_path)
            assert await first.fetchval("SELECT to_regclass($1)", f"runtime.{name}") is None
            assert not await first.fetchval("SELECT 1 FROM runtime.schema_migrations WHERE filename=$1", path.name)
            await asyncio.wait_for(asyncio.gather(
                apply_migrations(first, tmp_path), apply_migrations(second, tmp_path),
            ), timeout=5)
            await apply_migrations(first, tmp_path)
            assert await first.fetchval("SELECT to_regclass($1)", f"runtime.{name}") is not None
            assert await first.fetchval("SELECT count(*) FROM runtime.schema_migrations WHERE filename=$1", path.name) == 1
        finally:
            await first.execute(f"DROP TABLE IF EXISTS runtime.{name}")
            await first.execute("DELETE FROM runtime.schema_migrations WHERE filename=$1", path.name)
            await first.close()
            await second.close()

    asyncio.run(scenario())
