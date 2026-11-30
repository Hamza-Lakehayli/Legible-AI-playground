CREATE TABLE IF NOT EXISTS runtime.workflow_checkpoints (
    run_id       TEXT PRIMARY KEY REFERENCES runtime.runs(id) ON DELETE CASCADE,
    approval_id  TEXT NOT NULL UNIQUE REFERENCES runtime.approvals(id) ON DELETE CASCADE,
    version      INTEGER NOT NULL CHECK (version > 0),
    snapshot     JSONB NOT NULL CHECK (jsonb_typeof(snapshot) = 'object'),
    expires_at   TIMESTAMPTZ NOT NULL,
    claimed_at   TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS runtime.workflow_tool_executions (
    run_id         TEXT NOT NULL REFERENCES runtime.runs(id) ON DELETE CASCADE,
    execution_key  TEXT NOT NULL,
    result         JSONB NOT NULL,
    PRIMARY KEY (run_id, execution_key)
);
