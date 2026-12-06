ALTER TABLE runtime.runs ADD COLUMN guardrail_policy jsonb;

CREATE TABLE runtime.workspace_guardrails (
    workspace_id uuid PRIMARY KEY,
    pii_mode text NOT NULL CHECK (pii_mode IN ('redact', 'block')),
    require_refund_approval boolean NOT NULL,
    revision integer NOT NULL CHECK (revision > 0)
);

CREATE TABLE runtime.workspace_guardrail_changes (
    workspace_id uuid NOT NULL REFERENCES runtime.workspace_guardrails(workspace_id),
    revision integer NOT NULL,
    actor_id uuid NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT now(),
    previous_policy jsonb NOT NULL,
    effective_policy jsonb NOT NULL,
    PRIMARY KEY (workspace_id, revision)
);
