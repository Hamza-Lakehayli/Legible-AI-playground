CREATE TABLE runtime.admission_control (
    singleton boolean PRIMARY KEY CHECK (singleton),
    accepting boolean NOT NULL,
    billing_safe boolean NOT NULL
);
INSERT INTO runtime.admission_control VALUES (true, true, true);

CREATE TABLE runtime.hosted_model_attempts (
    id uuid PRIMARY KEY,
    run_id text NOT NULL,
    workspace_id uuid NOT NULL,
    month date NOT NULL,
    model text NOT NULL,
    reserved_microusd bigint NOT NULL CHECK (reserved_microusd > 0),
    settled_microusd bigint CHECK (settled_microusd >= 0 AND settled_microusd <= reserved_microusd),
    input_tokens integer CHECK (input_tokens >= 0),
    output_tokens integer CHECK (output_tokens >= 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX hosted_model_attempts_month_workspace ON runtime.hosted_model_attempts (month, workspace_id);
CREATE INDEX hosted_model_attempts_run ON runtime.hosted_model_attempts (run_id);
