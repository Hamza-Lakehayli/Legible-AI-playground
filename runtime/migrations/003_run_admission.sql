CREATE INDEX IF NOT EXISTS runs_active_idx ON runtime.runs (status)
WHERE status IN ('queued', 'running', 'waiting');

INSERT INTO runtime.usage_daily (workspace_id, day, runs)
SELECT workspace_id, (now() AT TIME ZONE 'UTC')::date, count(*)
FROM runtime.runs
WHERE started_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
  AND started_at < (date_trunc('day', now() AT TIME ZONE 'UTC') + interval '1 day') AT TIME ZONE 'UTC'
GROUP BY workspace_id
ON CONFLICT (workspace_id, day) DO UPDATE
SET runs = greatest(usage_daily.runs, EXCLUDED.runs);
