CREATE TABLE studio.applications (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    current_revision_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at TIMESTAMPTZ
);
CREATE TABLE studio.drafts (
    application_id UUID PRIMARY KEY REFERENCES studio.applications(id),
    config JSONB NOT NULL CHECK (jsonb_typeof(config) = 'object'),
    edit_version BIGINT NOT NULL DEFAULT 1 CHECK (edit_version > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE studio.editor_layouts (
    application_id UUID PRIMARY KEY REFERENCES studio.applications(id),
    layout JSONB NOT NULL,
    edit_version BIGINT NOT NULL DEFAULT 1 CHECK (edit_version > 0)
);
CREATE TABLE studio.revisions (
    id UUID PRIMARY KEY,
    application_id UUID NOT NULL REFERENCES studio.applications(id),
    version INTEGER NOT NULL CHECK (version > 0),
    config JSONB NOT NULL,
    layout JSONB NOT NULL,
    plan JSONB NOT NULL,
    semantic_hash CHAR(64) NOT NULL,
    compiler_version TEXT NOT NULL,
    notes TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (application_id, version),
    UNIQUE (application_id, id)
);
ALTER TABLE studio.applications ADD CONSTRAINT current_revision_owner
    FOREIGN KEY (id, current_revision_id) REFERENCES studio.revisions(application_id, id);
CREATE TABLE studio.preview_snapshots (
    id UUID PRIMARY KEY,
    application_id UUID NOT NULL REFERENCES studio.applications(id),
    edit_version BIGINT NOT NULL CHECK (edit_version > 0),
    config JSONB NOT NULL,
    plan JSONB NOT NULL,
    semantic_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (application_id, id)
);
CREATE FUNCTION studio.reject_snapshot_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Studio snapshots are immutable' USING ERRCODE = '23000';
END;
$$;
CREATE TRIGGER immutable_revision BEFORE UPDATE OR DELETE ON studio.revisions
    FOR EACH ROW EXECUTE FUNCTION studio.reject_snapshot_change();
CREATE TRIGGER immutable_preview BEFORE UPDATE OR DELETE ON studio.preview_snapshots
    FOR EACH ROW EXECUTE FUNCTION studio.reject_snapshot_change();
CREATE TABLE studio.runs (
    run_id UUID PRIMARY KEY,
    application_id UUID NOT NULL REFERENCES studio.applications(id),
    revision_id UUID,
    preview_id UUID,
    idempotency_key TEXT NOT NULL,
    request_hash CHAR(64) NOT NULL,
    semantic_hash CHAR(64) NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('simulate', 'live')),
    fixture_id TEXT,
    inputs JSONB NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('accepted','running','completed','failed','cancelled','interrupted')),
    max_model_attempts INTEGER NOT NULL CHECK (max_model_attempts BETWEEN 1 AND 32),
    max_tool_calls INTEGER NOT NULL CHECK (max_tool_calls BETWEEN 0 AND 32),
    model_attempts INTEGER NOT NULL DEFAULT 0 CHECK (model_attempts BETWEEN 0 AND max_model_attempts),
    tool_calls INTEGER NOT NULL DEFAULT 0 CHECK (tool_calls BETWEEN 0 AND max_tool_calls),
    agent_steps INTEGER NOT NULL DEFAULT 0 CHECK (agent_steps >= 0),
    sequence BIGINT NOT NULL DEFAULT 0 CHECK (sequence >= 0),
    output JSONB,
    error JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    UNIQUE (application_id, idempotency_key),
    FOREIGN KEY (application_id, revision_id) REFERENCES studio.revisions(application_id, id),
    FOREIGN KEY (application_id, preview_id) REFERENCES studio.preview_snapshots(application_id, id),
    CHECK ((revision_id IS NOT NULL) <> (preview_id IS NOT NULL)),
    CHECK (status = 'completed' OR output IS NULL),
    CHECK ((status IN ('accepted','running')) = (finished_at IS NULL))
);
CREATE INDEX runs_application_created ON studio.runs(application_id, created_at DESC);
CREATE TABLE studio.node_executions (
    execution_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES studio.runs(run_id),
    node_id TEXT NOT NULL,
    node_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running','completed','failed','cancelled','interrupted')),
    payload JSONB NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    UNIQUE (run_id, execution_id)
);
CREATE INDEX node_execution_run_node ON studio.node_executions(run_id, node_id);
CREATE TABLE studio.model_attempts (
    attempt_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES studio.runs(run_id),
    execution_id UUID NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    charged BOOLEAN NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('reserved','completed','failed','rejected','cancelled','interrupted')),
    payload JSONB NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    FOREIGN KEY (run_id, execution_id) REFERENCES studio.node_executions(run_id, execution_id)
);
CREATE UNIQUE INDEX model_reservation_ordinal ON studio.model_attempts(run_id, ordinal) WHERE charged;
CREATE INDEX model_attempt_execution ON studio.model_attempts(execution_id);
CREATE TABLE studio.tool_executions (
    call_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES studio.runs(run_id),
    execution_id UUID NOT NULL,
    node_id TEXT NOT NULL,
    role_id TEXT,
    owner TEXT NOT NULL CHECK (owner IN ('node','agent')),
    tool_id TEXT NOT NULL,
    version TEXT,
    mode TEXT NOT NULL CHECK (mode IN ('simulate','live')),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    charged BOOLEAN NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('reserved','completed','failed','rejected','cancelled','interrupted')),
    arguments JSONB NOT NULL,
    output JSONB,
    error JSONB,
    payload JSONB NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    FOREIGN KEY (run_id, execution_id) REFERENCES studio.node_executions(run_id, execution_id),
    CHECK ((owner = 'agent') = (role_id IS NOT NULL)),
    CHECK (status = 'completed' OR output IS NULL)
);
CREATE UNIQUE INDEX tool_reservation_ordinal ON studio.tool_executions(run_id, ordinal) WHERE charged;
CREATE INDEX tool_execution_run ON studio.tool_executions(run_id, started_at);
CREATE TABLE studio.run_events (
    run_id UUID NOT NULL REFERENCES studio.runs(run_id),
    sequence BIGINT NOT NULL,
    kind TEXT NOT NULL,
    execution_id UUID,
    node_id TEXT,
    status TEXT NOT NULL,
    metadata JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, sequence),
    FOREIGN KEY (run_id, execution_id) REFERENCES studio.node_executions(run_id, execution_id)
);
