CREATE TABLE runtime.provider_cooldowns (
    funding_mode text NOT NULL CHECK (funding_mode IN ('hosted_free', 'byok')),
    provider_id text NOT NULL CHECK (provider_id IN ('openai', 'groq', 'openrouter')),
    scope text NOT NULL CHECK (length(scope) BETWEEN 1 AND 96),
    retry_at timestamptz NOT NULL,
    PRIMARY KEY (funding_mode, provider_id, scope)
);
CREATE INDEX provider_cooldowns_expiry ON runtime.provider_cooldowns (retry_at);
