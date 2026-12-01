CREATE TABLE runtime.event_stream_leases (
    id UUID PRIMARY KEY,
    workspace_id UUID NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX event_stream_leases_expiry_idx ON runtime.event_stream_leases (expires_at);
