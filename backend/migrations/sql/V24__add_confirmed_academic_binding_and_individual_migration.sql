-- MC-SGI-AC-001 / PO-003.
-- Additive vínculo and individual curricular migration contract.
-- No legacy profile, certificate, decision or snapshot is rewritten here.

CREATE TABLE sgi_academic_bindings (
    binding_id TEXT PRIMARY KEY,
    student_user_id TEXT NOT NULL UNIQUE REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    enrollment_raw TEXT NOT NULL,
    status TEXT NOT NULL,
    derivation_status TEXT NOT NULL,
    derivation_rule TEXT NOT NULL,
    derived_data JSONB NOT NULL,
    course_id TEXT REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    initial_grade_id TEXT,
    current_grade_id TEXT,
    confirmed_by TEXT REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    confirmed_at TIMESTAMPTZ,
    rejection_reason TEXT,
    state_version BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_bindings_status_check
        CHECK (status IN ('PENDING_CONFIRMATION', 'CONFIRMED', 'REJECTED')),
    CONSTRAINT sgi_academic_bindings_derivation_status_check
        CHECK (derivation_status IN ('PARTIAL', 'INDETERMINATE')),
    CONSTRAINT sgi_academic_bindings_derived_data_check
        CHECK (jsonb_typeof(derived_data) = 'object'),
    CONSTRAINT sgi_academic_bindings_state_version_check
        CHECK (state_version >= 1),
    CONSTRAINT sgi_academic_bindings_grade_course_fk
        FOREIGN KEY (initial_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_academic_bindings_current_grade_course_fk
        FOREIGN KEY (current_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_academic_bindings_confirmed_fields_check
        CHECK (
            (status = 'CONFIRMED' AND course_id IS NOT NULL
                AND initial_grade_id IS NOT NULL AND current_grade_id IS NOT NULL
                AND confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL)
            OR (status <> 'CONFIRMED')
        ),
    CONSTRAINT sgi_academic_bindings_rejected_reason_check
        CHECK (status <> 'REJECTED' OR char_length(BTRIM(rejection_reason)) >= 1)
);
CREATE INDEX sgi_academic_bindings_status_course_idx
    ON sgi_academic_bindings (status, course_id, updated_at DESC);

CREATE TABLE sgi_academic_binding_events (
    event_id TEXT PRIMARY KEY,
    binding_id TEXT NOT NULL REFERENCES sgi_academic_bindings(binding_id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    status TEXT NOT NULL,
    snapshot JSONB NOT NULL,
    actor_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    state_version BIGINT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_binding_events_type_check
        CHECK (event_type IN ('SUBMITTED', 'UPDATED', 'CONFIRMED', 'REJECTED')),
    CONSTRAINT sgi_academic_binding_events_status_check
        CHECK (status IN ('PENDING_CONFIRMATION', 'CONFIRMED', 'REJECTED')),
    CONSTRAINT sgi_academic_binding_events_snapshot_check
        CHECK (jsonb_typeof(snapshot) = 'object'),
    CONSTRAINT sgi_academic_binding_events_version_check
        CHECK (state_version >= 1)
);
CREATE INDEX sgi_academic_binding_events_binding_idx
    ON sgi_academic_binding_events (binding_id, occurred_at, state_version);

CREATE TABLE sgi_curriculum_grade_successions (
    succession_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    source_grade_id TEXT NOT NULL,
    target_grade_id TEXT NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE,
    source_reference TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_curriculum_grade_successions_source_fk
        FOREIGN KEY (source_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_curriculum_grade_successions_target_fk
        FOREIGN KEY (target_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_curriculum_grade_successions_direction_check
        CHECK (source_grade_id <> target_grade_id),
    CONSTRAINT sgi_curriculum_grade_successions_range_check
        CHECK (effective_to IS NULL OR effective_from <= effective_to),
    CONSTRAINT sgi_curriculum_grade_successions_source_check
        CHECK (char_length(BTRIM(source_reference)) >= 1),
    CONSTRAINT sgi_curriculum_grade_successions_unique
        UNIQUE (course_id, source_grade_id, target_grade_id, effective_from)
);

CREATE TABLE sgi_curriculum_migration_requests (
    request_id TEXT PRIMARY KEY,
    binding_id TEXT NOT NULL REFERENCES sgi_academic_bindings(binding_id) ON DELETE RESTRICT,
    student_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    source_grade_id TEXT NOT NULL,
    target_grade_id TEXT NOT NULL,
    state TEXT NOT NULL,
    justification TEXT NOT NULL,
    student_complement TEXT,
    requested_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    requested_at TIMESTAMPTZ NOT NULL,
    decided_by TEXT REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    decided_at TIMESTAMPTZ,
    decision_justification TEXT,
    state_version BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_curriculum_migration_requests_state_check
        CHECK (state IN ('REQUESTED', 'NEEDS_INFORMATION', 'APPROVED', 'REJECTED', 'CANCELLED')),
    CONSTRAINT sgi_curriculum_migration_requests_direction_check
        CHECK (source_grade_id <> target_grade_id),
    CONSTRAINT sgi_curriculum_migration_requests_justification_check
        CHECK (char_length(BTRIM(justification)) >= 1),
    CONSTRAINT sgi_curriculum_migration_requests_source_fk
        FOREIGN KEY (source_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_curriculum_migration_requests_target_fk
        FOREIGN KEY (target_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_curriculum_migration_requests_version_check
        CHECK (state_version >= 1)
);
CREATE UNIQUE INDEX sgi_curriculum_migration_requests_one_open_idx
    ON sgi_curriculum_migration_requests (binding_id)
    WHERE state IN ('REQUESTED', 'NEEDS_INFORMATION');
CREATE INDEX sgi_curriculum_migration_requests_course_state_idx
    ON sgi_curriculum_migration_requests (course_id, state, requested_at);

CREATE TABLE sgi_curriculum_migration_events (
    event_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES sgi_curriculum_migration_requests(request_id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    state TEXT NOT NULL,
    snapshot JSONB NOT NULL,
    actor_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    state_version BIGINT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_curriculum_migration_events_type_check
        CHECK (event_type IN ('REQUESTED', 'COMPLEMENTED', 'NEEDS_INFORMATION', 'APPROVED', 'REJECTED', 'CANCELLED')),
    CONSTRAINT sgi_curriculum_migration_events_state_check
        CHECK (state IN ('REQUESTED', 'NEEDS_INFORMATION', 'APPROVED', 'REJECTED', 'CANCELLED')),
    CONSTRAINT sgi_curriculum_migration_events_snapshot_check
        CHECK (jsonb_typeof(snapshot) = 'object'),
    CONSTRAINT sgi_curriculum_migration_events_version_check
        CHECK (state_version >= 1)
);
CREATE INDEX sgi_curriculum_migration_events_request_idx
    ON sgi_curriculum_migration_events (request_id, occurred_at, state_version);

CREATE OR REPLACE FUNCTION sgi_protect_academic_binding_event_history()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'academic binding event history is immutable';
END;
$$;
CREATE TRIGGER sgi_academic_binding_events_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_binding_events
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_binding_event_history();

CREATE TRIGGER sgi_curriculum_migration_events_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_curriculum_migration_events
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_binding_event_history();
