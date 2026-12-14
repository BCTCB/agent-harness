-- P4 adds evidence without rewriting existing snapshots, tasks or checksums.
ALTER TABLE studio.model_attempts ADD CONSTRAINT model_attempt_run_identity UNIQUE (run_id,attempt_id);
CREATE TABLE studio.candidates (
    candidate_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES studio.runs(run_id),
    execution_id UUID NOT NULL,
    region_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision BETWEEN 0 AND 3),
    previous_candidate_id UUID,
    candidate_hash CHAR(64) NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (run_id,candidate_id),
    UNIQUE (run_id,region_id,revision),
    FOREIGN KEY (run_id,execution_id) REFERENCES studio.node_executions(run_id,execution_id),
    FOREIGN KEY (run_id,previous_candidate_id) REFERENCES studio.candidates(run_id,candidate_id)
);
CREATE TABLE studio.checks (
    check_id UUID PRIMARY KEY,
    run_id UUID NOT NULL,
    candidate_id UUID NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('passed','failed','unknown')),
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    FOREIGN KEY (run_id,candidate_id) REFERENCES studio.candidates(run_id,candidate_id)
);
CREATE INDEX checks_candidate ON studio.checks(run_id,candidate_id);
CREATE TABLE studio.reviews (
    review_id UUID PRIMARY KEY,
    run_id UUID NOT NULL,
    candidate_id UUID NOT NULL,
    execution_id UUID NOT NULL,
    attempt_id UUID,
    verdict TEXT NOT NULL CHECK (verdict IN ('pass','revise','reject')),
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (run_id,review_id),
    FOREIGN KEY (run_id,candidate_id) REFERENCES studio.candidates(run_id,candidate_id),
    FOREIGN KEY (run_id,execution_id) REFERENCES studio.node_executions(run_id,execution_id),
    FOREIGN KEY (run_id,attempt_id) REFERENCES studio.model_attempts(run_id,attempt_id),
    CHECK (verdict != 'pass' OR attempt_id IS NOT NULL)
);
CREATE TABLE studio.approvals (
    approval_id UUID PRIMARY KEY,
    run_id UUID NOT NULL,
    candidate_id UUID NOT NULL,
    review_id UUID NOT NULL,
    review_attempt_id UUID NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (run_id,approval_id),
    FOREIGN KEY (run_id,candidate_id) REFERENCES studio.candidates(run_id,candidate_id),
    FOREIGN KEY (run_id,review_id) REFERENCES studio.reviews(run_id,review_id),
    FOREIGN KEY (run_id,review_attempt_id) REFERENCES studio.model_attempts(run_id,attempt_id)
);
ALTER TABLE studio.runs ADD COLUMN approval_id UUID;
ALTER TABLE studio.runs ADD CONSTRAINT approved_run_owner FOREIGN KEY (run_id,approval_id) REFERENCES studio.approvals(run_id,approval_id);
CREATE FUNCTION studio.immutable_review_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Review evidence is immutable' USING ERRCODE = '23000'; END;
$$;
CREATE TRIGGER candidates_immutable BEFORE UPDATE OR DELETE ON studio.candidates FOR EACH ROW EXECUTE FUNCTION studio.immutable_review_evidence();
CREATE TRIGGER checks_immutable BEFORE UPDATE OR DELETE ON studio.checks FOR EACH ROW EXECUTE FUNCTION studio.immutable_review_evidence();
CREATE TRIGGER reviews_immutable BEFORE UPDATE OR DELETE ON studio.reviews FOR EACH ROW EXECUTE FUNCTION studio.immutable_review_evidence();
CREATE TRIGGER approvals_immutable BEFORE UPDATE OR DELETE ON studio.approvals FOR EACH ROW EXECUTE FUNCTION studio.immutable_review_evidence();
