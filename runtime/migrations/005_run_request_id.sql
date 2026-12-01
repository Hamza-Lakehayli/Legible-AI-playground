ALTER TABLE runtime.runs
    ADD COLUMN request_id UUID,
    ADD COLUMN request_digest TEXT,
    ADD CONSTRAINT runs_request_identity_pair
        CHECK ((request_id IS NULL) = (request_digest IS NULL));

CREATE UNIQUE INDEX runs_request_identity_idx
ON runtime.runs (workspace_id, user_id, request_id)
WHERE request_id IS NOT NULL;
