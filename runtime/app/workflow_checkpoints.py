"""Postgres primitives for a new worker to claim a saved approval exactly once."""

import json
from datetime import datetime
from typing import Any

from asyncpg import Connection, Record


async def save_checkpoint(
    conn: Connection, run_id: str, approval_id: str, expires_at: datetime,
    snapshot: dict[str, Any],
) -> bool:
    """Save a new wait, or replace the previously claimed wait on this run."""
    return await conn.fetchval(
        """INSERT INTO runtime.workflow_checkpoints
           (run_id, approval_id, version, snapshot, expires_at)
           SELECT $1, $2, 1, $3::jsonb, $4
           FROM runtime.approvals WHERE id = $2 AND run_id = $1 AND status = 'pending'
           ON CONFLICT (run_id) DO UPDATE
           SET approval_id = EXCLUDED.approval_id, version = EXCLUDED.version,
               snapshot = EXCLUDED.snapshot, expires_at = EXCLUDED.expires_at,
               claimed_at = NULL
           WHERE workflow_checkpoints.claimed_at IS NOT NULL
             AND workflow_checkpoints.approval_id <> EXCLUDED.approval_id
           RETURNING true""",
        run_id, approval_id, json.dumps(snapshot), expires_at,
    ) is True


async def claim_resume(conn: Connection, run_id: str, approval_id: str) -> Record | None:
    return await conn.fetchrow(
        """UPDATE runtime.workflow_checkpoints AS checkpoint
           SET claimed_at = clock_timestamp()
           FROM runtime.approvals AS approval
           WHERE checkpoint.run_id = $1 AND checkpoint.approval_id = $2
             AND checkpoint.claimed_at IS NULL AND checkpoint.version = 1
             AND approval.id = checkpoint.approval_id AND approval.run_id = checkpoint.run_id
             AND approval.status IN ('approved', 'edited', 'rejected', 'expired')
           RETURNING checkpoint.*, approval.status AS decision, approval.arguments, approval.decided_by""",
        run_id, approval_id,
    )
