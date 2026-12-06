CREATE TABLE runtime.hosted_budget_anomalies (
    attempt_id uuid PRIMARY KEY REFERENCES runtime.hosted_model_attempts(id) ON DELETE CASCADE,
    first_observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    input_ceiling integer NOT NULL CHECK (input_ceiling > 0),
    output_ceiling integer NOT NULL CHECK (output_ceiling > 0),
    input_rate_microusd_per_million integer NOT NULL CHECK (input_rate_microusd_per_million > 0),
    output_rate_microusd_per_million integer NOT NULL CHECK (output_rate_microusd_per_million > 0),
    observed_input_tokens bigint CHECK (observed_input_tokens >= 0),
    observed_output_tokens bigint CHECK (observed_output_tokens >= 0),
    input_exceeded boolean NOT NULL,
    output_exceeded boolean NOT NULL,
    input_overflow boolean NOT NULL,
    output_overflow boolean NOT NULL,
    CHECK (input_exceeded OR output_exceeded)
);
