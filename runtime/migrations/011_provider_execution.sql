CREATE TABLE runtime.provider_connections (
    id uuid PRIMARY KEY,
    workspace_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    provider_id text NOT NULL CHECK (provider_id IN ('openai','groq','openrouter')),
    generation integer NOT NULL CHECK (generation > 0),
    state text NOT NULL CHECK (state IN ('active','revoked')),
    ciphertext bytea,
    nonce bytea,
    key_version text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    rotated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    checked_at timestamptz,
    check_status text CHECK (check_status IN ('connected','invalid','rate_limited','unavailable')),
    CHECK ((state='active' AND ciphertext IS NOT NULL AND octet_length(nonce)=12 AND key_version IS NOT NULL)
        OR (state='revoked' AND ciphertext IS NULL AND nonce IS NULL AND key_version IS NULL))
);
CREATE UNIQUE INDEX provider_connection_active ON runtime.provider_connections(workspace_id, provider_id) WHERE state='active';

CREATE TABLE runtime.provider_connection_events (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    connection_id uuid NOT NULL REFERENCES runtime.provider_connections(id),
    workspace_id uuid NOT NULL,
    actor uuid NOT NULL,
    action text NOT NULL,
    outcome text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE runtime.provider_mutation_grants (nonce uuid PRIMARY KEY, expires_at timestamptz NOT NULL);

ALTER TABLE runtime.runs ADD COLUMN inference jsonb;
CREATE TABLE runtime.byok_usage_daily (
    workspace_id uuid NOT NULL,
    day date NOT NULL,
    runs integer NOT NULL CHECK (runs >= 0),
    PRIMARY KEY (workspace_id,day)
);
CREATE TABLE runtime.byok_model_attempts (
    id uuid PRIMARY KEY,
    run_id text NOT NULL,
    provider_id text NOT NULL,
    model_id text NOT NULL,
    revision text NOT NULL,
    reserved_tokens integer NOT NULL,
    input_tokens integer,
    output_tokens integer,
    outcome text NOT NULL DEFAULT 'usage_unknown',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX byok_model_attempt_run ON runtime.byok_model_attempts (run_id);
