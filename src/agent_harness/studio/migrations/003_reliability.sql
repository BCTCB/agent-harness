-- Explicit one-time account creation. Restarts never create or reset accounts.
CREATE TABLE studio.budget_accounts (
    id TEXT PRIMARY KEY CHECK (id IN ('simulate','live')),
    model_limit BIGINT NOT NULL CHECK (model_limit >= 0),
    tool_limit BIGINT NOT NULL CHECK (tool_limit >= 0),
    model_used BIGINT NOT NULL CHECK (model_used >= 0 AND model_used <= model_limit),
    tool_used BIGINT NOT NULL CHECK (tool_used >= 0 AND tool_used <= tool_limit),
    edit_version BIGINT NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO studio.budget_accounts(id,model_limit,tool_limit,model_used,tool_used)
SELECT mode, CASE WHEN mode='simulate' THEN greatest(10000,models) ELSE models END,
             CASE WHEN mode='simulate' THEN greatest(10000,tools) ELSE tools END, models,tools
FROM (SELECT mode,
    (SELECT count(*) FROM studio.model_attempts a JOIN studio.runs r ON r.run_id=a.run_id WHERE r.mode=m.mode AND (a.payload->>'charged')::boolean) AS models,
    (SELECT count(*) FROM studio.tool_executions t JOIN studio.runs r ON r.run_id=t.run_id WHERE r.mode=m.mode AND t.charged) AS tools
    FROM (VALUES ('simulate'),('live')) m(mode)) totals;
CREATE TABLE studio.budget_changes (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES studio.budget_accounts(id),
    previous_model_limit BIGINT NOT NULL,
    previous_tool_limit BIGINT NOT NULL,
    model_limit BIGINT NOT NULL,
    tool_limit BIGINT NOT NULL,
    model_used BIGINT NOT NULL,
    tool_used BIGINT NOT NULL,
    authorization_ref TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TRIGGER budget_changes_immutable BEFORE UPDATE OR DELETE ON studio.budget_changes FOR EACH ROW EXECUTE FUNCTION studio.reject_snapshot_change();
ALTER TABLE studio.runs ADD COLUMN budget_account_id TEXT REFERENCES studio.budget_accounts(id);
ALTER TABLE studio.runs ADD COLUMN cancel_requested BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE studio.runs ADD COLUMN retry_of UUID REFERENCES studio.runs(run_id);
ALTER TABLE studio.runs ADD COLUMN deadline_at TIMESTAMPTZ;
UPDATE studio.runs r SET budget_account_id=mode, deadline_at=created_at+make_interval(secs =>
    (CASE WHEN revision_id IS NOT NULL THEN (SELECT (config->'execution'->>'timeout_seconds')::integer FROM studio.revisions WHERE id=r.revision_id)
          ELSE (SELECT (config->'execution'->>'timeout_seconds')::integer FROM studio.preview_snapshots WHERE id=r.preview_id) END));
ALTER TABLE studio.runs ALTER COLUMN budget_account_id SET NOT NULL;
ALTER TABLE studio.runs ALTER COLUMN deadline_at SET NOT NULL;
CREATE TABLE studio.admission_state (id INTEGER PRIMARY KEY CHECK (id=1));
INSERT INTO studio.admission_state VALUES (1);
CREATE TABLE studio.http_requests (
    request_id UUID PRIMARY KEY,
    run_id UUID NOT NULL,
    attempt_id UUID NOT NULL UNIQUE,
    provider TEXT NOT NULL,
    method TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('started','completed','failed','unknown')),
    http_status INTEGER,
    error_code TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    FOREIGN KEY (run_id,attempt_id) REFERENCES studio.model_attempts(run_id,attempt_id)
);
CREATE INDEX http_requests_run ON studio.http_requests(run_id,started_at);
