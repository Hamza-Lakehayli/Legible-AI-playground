ALTER TABLE runtime.hosted_model_attempts ADD COLUMN provider_id text,
    ADD COLUMN clearance_revision text,
    ADD COLUMN tariff text NOT NULL DEFAULT 'verified_paid';
ALTER TABLE runtime.hosted_model_attempts DROP CONSTRAINT hosted_model_attempts_reserved_microusd_check;
ALTER TABLE runtime.hosted_model_attempts ADD CHECK (
    (tariff='verified_paid' AND reserved_microusd>0) OR
    (tariff='verified_zero' AND reserved_microusd=0 AND provider_id IS NOT NULL AND clearance_revision IS NOT NULL)
);
ALTER TABLE runtime.hosted_budget_anomalies
    DROP CONSTRAINT hosted_budget_anomalies_input_rate_microusd_per_million_check,
    DROP CONSTRAINT hosted_budget_anomalies_output_rate_microusd_per_million_check;
ALTER TABLE runtime.hosted_budget_anomalies ADD CHECK (
    input_rate_microusd_per_million>=0 AND output_rate_microusd_per_million>=0
);

CREATE TABLE runtime.provider_quota_reservations (
    attempt_id uuid PRIMARY KEY REFERENCES runtime.hosted_model_attempts(id),
    provider_id text NOT NULL,
    scope_alias text NOT NULL,
    model_id text NOT NULL,
    reserved_tokens integer NOT NULL CHECK (reserved_tokens>0),
    settled_tokens integer CHECK (settled_tokens>=0 AND settled_tokens<=reserved_tokens),
    reserved_at timestamptz NOT NULL
);
CREATE INDEX provider_capacity_scope_time ON runtime.provider_quota_reservations(provider_id,scope_alias,reserved_at);
