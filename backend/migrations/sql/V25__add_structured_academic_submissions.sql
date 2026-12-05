-- MC-SGI-AC-001 / PO-004.
-- Additive submission aggregate. Legacy certificate tables and snapshots remain
-- readable and are not rewritten by this migration.

CREATE TABLE sgi_academic_submissions (
    submission_id TEXT PRIMARY KEY,
    student_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    binding_id TEXT NOT NULL REFERENCES sgi_academic_bindings(binding_id) ON DELETE RESTRICT,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    grade_id TEXT NOT NULL REFERENCES sgi_curriculum_grades(grade_id) ON DELETE RESTRICT,
    activity_id TEXT NOT NULL REFERENCES sgi_academic_activities(activity_id) ON DELETE RESTRICT,
    activity_version_id TEXT NOT NULL REFERENCES sgi_academic_activity_versions(activity_version_id) ON DELETE RESTRICT,
    form_data JSONB NOT NULL,
    observations TEXT,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    state_version BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    submitted_at TIMESTAMPTZ,
    decided_at TIMESTAMPTZ,
    recognized_hours INTEGER NOT NULL DEFAULT 0,
    decision_reason TEXT,
    CONSTRAINT sgi_academic_submissions_form_check CHECK (jsonb_typeof(form_data) = 'object'),
    CONSTRAINT sgi_academic_submissions_observations_check CHECK (observations IS NULL OR char_length(observations) <= 4000),
    CONSTRAINT sgi_academic_submissions_status_check CHECK (
        status IN ('DRAFT', 'SUBMITTED', 'UNDER_REVIEW', 'NEEDS_INFORMATION', 'APPROVED', 'REJECTED', 'CANCELLED')
    ),
    CONSTRAINT sgi_academic_submissions_version_check CHECK (state_version >= 1),
    CONSTRAINT sgi_academic_submissions_hours_check CHECK (recognized_hours BETWEEN 0 AND 1000),
    CONSTRAINT sgi_academic_submissions_decision_fields_check CHECK (
        (status IN ('APPROVED', 'REJECTED') AND decided_at IS NOT NULL AND decision_reason IS NOT NULL)
        OR status NOT IN ('APPROVED', 'REJECTED')
    )
);

CREATE INDEX sgi_academic_submissions_student_order_idx
    ON sgi_academic_submissions (student_user_id, created_at DESC, submission_id DESC);
CREATE INDEX sgi_academic_submissions_validator_queue_idx
    ON sgi_academic_submissions (course_id, status, created_at, submission_id);

CREATE TABLE sgi_academic_submission_evidence (
    evidence_id TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES sgi_academic_submissions(submission_id) ON DELETE RESTRICT,
    position INTEGER NOT NULL,
    original_filename TEXT NOT NULL,
    storage_reference TEXT NOT NULL,
    content_hash_algorithm TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    extension TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mime_type TEXT NOT NULL,
    uploaded_at TIMESTAMPTZ NOT NULL,
    uploaded_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    CONSTRAINT sgi_academic_submission_evidence_position_check CHECK (position BETWEEN 1 AND 5),
    CONSTRAINT sgi_academic_submission_evidence_extension_check CHECK (extension IN ('pdf', 'jpg', 'jpeg', 'png')),
    CONSTRAINT sgi_academic_submission_evidence_size_check CHECK (size_bytes > 0),
    CONSTRAINT sgi_academic_submission_evidence_algorithm_check CHECK (content_hash_algorithm = 'sha256-v1'),
    CONSTRAINT sgi_academic_submission_evidence_hash_check CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT sgi_academic_submission_evidence_reference_check CHECK (storage_reference ~ '^ev1_[0-9a-f]{32}$')
);
CREATE UNIQUE INDEX sgi_academic_submission_evidence_position_unique
    ON sgi_academic_submission_evidence (submission_id, position);
CREATE INDEX sgi_academic_submission_evidence_submission_idx
    ON sgi_academic_submission_evidence (submission_id, position);

CREATE TABLE sgi_academic_submission_events (
    event_id TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES sgi_academic_submissions(submission_id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    previous_status TEXT,
    new_status TEXT NOT NULL,
    actor_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    reason TEXT,
    state_version BIGINT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_submission_events_type_check CHECK (
        event_type IN ('CREATED', 'UPDATED', 'SUBMITTED', 'UNDER_REVIEW', 'NEEDS_INFORMATION', 'COMPLEMENTED', 'DECISION', 'CANCELLED')
    ),
    CONSTRAINT sgi_academic_submission_events_status_check CHECK (
        new_status IN ('DRAFT', 'SUBMITTED', 'UNDER_REVIEW', 'NEEDS_INFORMATION', 'APPROVED', 'REJECTED', 'CANCELLED')
        AND (previous_status IS NULL OR previous_status IN ('DRAFT', 'SUBMITTED', 'UNDER_REVIEW', 'NEEDS_INFORMATION', 'APPROVED', 'REJECTED', 'CANCELLED'))
    ),
    CONSTRAINT sgi_academic_submission_events_version_check CHECK (state_version >= 1)
);
CREATE INDEX sgi_academic_submission_events_order_idx
    ON sgi_academic_submission_events (submission_id, occurred_at, event_id);

CREATE TABLE sgi_academic_submission_decision_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    submission_id TEXT NOT NULL REFERENCES sgi_academic_submissions(submission_id) ON DELETE RESTRICT,
    event_id TEXT NOT NULL REFERENCES sgi_academic_submission_events(event_id) ON DELETE RESTRICT,
    outcome TEXT NOT NULL,
    recognized_hours INTEGER NOT NULL,
    snapshot JSONB NOT NULL,
    decided_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    decided_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_submission_snapshots_outcome_check CHECK (outcome IN ('APPROVED', 'REJECTED')),
    CONSTRAINT sgi_academic_submission_snapshots_hours_check CHECK (recognized_hours BETWEEN 0 AND 1000),
    CONSTRAINT sgi_academic_submission_snapshots_object_check CHECK (jsonb_typeof(snapshot) = 'object'),
    CONSTRAINT sgi_academic_submission_snapshots_event_unique UNIQUE (submission_id, event_id)
);
CREATE INDEX sgi_academic_submission_snapshots_order_idx
    ON sgi_academic_submission_decision_snapshots (submission_id, decided_at, snapshot_id);

CREATE OR REPLACE FUNCTION sgi_protect_academic_submission_history()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'academic submission history is immutable';
END;
$$;

CREATE TRIGGER sgi_academic_submission_events_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_submission_events
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_submission_history();

CREATE TRIGGER sgi_academic_submission_snapshots_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_submission_decision_snapshots
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_submission_history();

CREATE OR REPLACE FUNCTION sgi_protect_academic_submission_final_state()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('APPROVED', 'REJECTED') AND (
        OLD.status IS DISTINCT FROM NEW.status
        OR OLD.form_data IS DISTINCT FROM NEW.form_data
        OR OLD.observations IS DISTINCT FROM NEW.observations
        OR OLD.recognized_hours IS DISTINCT FROM NEW.recognized_hours
        OR OLD.decision_reason IS DISTINCT FROM NEW.decision_reason
        OR OLD.decided_at IS DISTINCT FROM NEW.decided_at
    ) THEN
        RAISE EXCEPTION 'final academic submission decision is immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER sgi_academic_submission_final_state_trigger
BEFORE UPDATE ON sgi_academic_submissions
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_submission_final_state();

