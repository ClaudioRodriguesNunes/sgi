-- SGI E2E-01 / HY-08 / O-02.
-- Structured, append-only complement rounds. Existing submissions, evidence and
-- decisions remain readable and are not rewritten by this migration.

CREATE TABLE sgi_academic_submission_complement_requests (
    request_id TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES sgi_academic_submissions(submission_id) ON DELETE RESTRICT,
    requested_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    requested_at TIMESTAMPTZ NOT NULL,
    requested_form_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
    request_evidence BOOLEAN NOT NULL DEFAULT FALSE,
    request_observations BOOLEAN NOT NULL DEFAULT FALSE,
    instruction TEXT NOT NULL,
    round_number INTEGER NOT NULL,
    CONSTRAINT sgi_academic_submission_complement_requests_fields_check
        CHECK (jsonb_typeof(requested_form_fields) = 'array'),
    CONSTRAINT sgi_academic_submission_complement_requests_instruction_check
        CHECK (char_length(trim(instruction)) BETWEEN 1 AND 2000),
    CONSTRAINT sgi_academic_submission_complement_requests_round_check
        CHECK (round_number >= 1),
    CONSTRAINT sgi_academic_submission_complement_requests_need_check
        CHECK (jsonb_array_length(requested_form_fields) > 0 OR request_evidence OR request_observations),
    CONSTRAINT sgi_academic_submission_complement_requests_round_unique
        UNIQUE (submission_id, round_number),
    CONSTRAINT sgi_academic_submission_complement_requests_submission_request_unique
        UNIQUE (submission_id, request_id)
);
CREATE INDEX sgi_academic_submission_complement_requests_submission_idx
    ON sgi_academic_submission_complement_requests (submission_id, round_number);

ALTER TABLE sgi_academic_submission_evidence
    DROP CONSTRAINT sgi_academic_submission_evidence_position_check;
ALTER TABLE sgi_academic_submission_evidence
    ADD CONSTRAINT sgi_academic_submission_evidence_position_check CHECK (position >= 1);
ALTER TABLE sgi_academic_submission_evidence
    ADD COLUMN complement_request_id TEXT REFERENCES sgi_academic_submission_complement_requests(request_id) ON DELETE RESTRICT,
    ADD COLUMN replaces_evidence_id TEXT REFERENCES sgi_academic_submission_evidence(evidence_id) ON DELETE RESTRICT;
CREATE INDEX sgi_academic_submission_evidence_complement_idx
    ON sgi_academic_submission_evidence (complement_request_id);

CREATE TABLE sgi_academic_submission_complement_responses (
    response_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES sgi_academic_submission_complement_requests(request_id) ON DELETE RESTRICT,
    submission_id TEXT NOT NULL REFERENCES sgi_academic_submissions(submission_id) ON DELETE RESTRICT,
    responded_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    responded_at TIMESTAMPTZ NOT NULL,
    previous_form_data JSONB NOT NULL,
    response_form_data JSONB NOT NULL,
    previous_observations TEXT,
    response_observations TEXT,
    result_observations TEXT,
    response_evidence_id TEXT REFERENCES sgi_academic_submission_evidence(evidence_id) ON DELETE RESTRICT,
    CONSTRAINT sgi_academic_submission_complement_responses_previous_form_check
        CHECK (jsonb_typeof(previous_form_data) = 'object'),
    CONSTRAINT sgi_academic_submission_complement_responses_response_form_check
        CHECK (jsonb_typeof(response_form_data) = 'object'),
    CONSTRAINT sgi_academic_submission_complement_responses_request_unique
        UNIQUE (request_id),
    CONSTRAINT sgi_academic_submission_complement_responses_submission_request_fk
        FOREIGN KEY (submission_id, request_id)
        REFERENCES sgi_academic_submission_complement_requests(submission_id, request_id)
);
CREATE INDEX sgi_academic_submission_complement_responses_submission_idx
    ON sgi_academic_submission_complement_responses (submission_id, responded_at, response_id);

CREATE OR REPLACE FUNCTION sgi_protect_academic_submission_complement_history()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'academic submission complement history is immutable';
END;
$$;

CREATE TRIGGER sgi_academic_submission_complement_requests_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_submission_complement_requests
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_submission_complement_history();

CREATE TRIGGER sgi_academic_submission_complement_responses_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_submission_complement_responses
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_submission_complement_history();
