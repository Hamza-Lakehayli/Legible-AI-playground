"""Runtime-owned policy; callers serialize admission and writes on the same lock."""

import json

from .guardrails import BASELINE, Policy


async def read_policy(conn, workspace: str) -> Policy:
    row = await conn.fetchrow(
        """SELECT pii_mode, require_refund_approval, revision
           FROM runtime.workspace_guardrails WHERE workspace_id = $1::uuid""", workspace,
    )
    return Policy(**dict(row)) if row is not None else BASELINE


async def change_policy(conn, workspace: str, actor: str, proposed: Policy) -> Policy | None:
    before = await read_policy(conn, workspace)
    if before.revision != proposed.revision:
        return None
    policy = Policy(proposed.pii_mode, proposed.require_refund_approval, before.revision + 1)
    await conn.execute(
        """INSERT INTO runtime.workspace_guardrails (workspace_id, pii_mode, require_refund_approval, revision)
           VALUES ($1::uuid, $2, $3, $4)
           ON CONFLICT (workspace_id) DO UPDATE SET
             pii_mode = excluded.pii_mode, require_refund_approval = excluded.require_refund_approval,
             revision = excluded.revision""",
        workspace, policy.pii_mode, policy.require_refund_approval, policy.revision,
    )
    await conn.execute(
        """INSERT INTO runtime.workspace_guardrail_changes
             (workspace_id, actor_id, revision, previous_policy, effective_policy)
           VALUES ($1::uuid, $2::uuid, $3, $4::jsonb, $5::jsonb)""",
        workspace, actor, policy.revision, json.dumps(before.snapshot()), json.dumps(policy.snapshot()),
    )
    return policy


async def policy_summary(conn, workspace: str) -> dict:
    rows = await conn.fetch(
        """WITH recent AS (
               SELECT id FROM runtime.runs
               WHERE workspace_id = $1::uuid AND guardrail_policy IS NOT NULL
                 AND started_at >= (date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
                                  - interval '6 days'
               ORDER BY started_at DESC, id DESC LIMIT 1000
           )
           SELECT e.payload->>'category' AS category, e.payload->>'action' AS action,
                  count(DISTINCT e.run_id) AS affected_runs,
                  sum((e.payload->>'count')::integer) AS count
           FROM recent JOIN runtime.run_events e ON e.run_id = recent.id
           WHERE e.type = 'guardrail.applied'
           GROUP BY category, action ORDER BY category, action""", workspace,
    )
    return {"decision_counts": [dict(row) for row in rows]}
