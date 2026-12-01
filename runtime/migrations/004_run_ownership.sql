ALTER TABLE runtime.runs
    ADD COLUMN IF NOT EXISTS worker_id UUID,
    ADD COLUMN IF NOT EXISTS lease_until TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS runs_active_lease_idx ON runtime.runs (lease_until)
WHERE worker_id IS NOT NULL AND status IN ('queued', 'running', 'waiting');
