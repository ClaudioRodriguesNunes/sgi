-- OV1-10: versioned deadline, explicit configuration lifecycle, deep-copy
-- provenance, and a fail-closed curriculum-migration contract.

CREATE TABLE sgi_submission_deadline_policies (
    policy_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    months INTEGER NOT NULL DEFAULT 6,
    version_number BIGINT NOT NULL,
    effective_from TIMESTAMPTZ NOT NULL,
    effective_to TIMESTAMPTZ,
    configured_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    configured_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_submission_deadline_policy_months_check
        CHECK (months BETWEEN 1 AND 120),
    CONSTRAINT sgi_submission_deadline_policy_range_check
        CHECK (effective_to IS NULL OR effective_from < effective_to),
    CONSTRAINT sgi_submission_deadline_policy_version_unique
        UNIQUE (course_id, version_number)
);

CREATE UNIQUE INDEX sgi_submission_deadline_policy_current_idx
ON sgi_submission_deadline_policies (course_id)
WHERE effective_to IS NULL;

CREATE FUNCTION sgi_protect_submission_deadline_policy()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'submission deadline policy history is immutable';
    END IF;
    IF OLD.policy_id IS DISTINCT FROM NEW.policy_id
       OR OLD.course_id IS DISTINCT FROM NEW.course_id
       OR OLD.months IS DISTINCT FROM NEW.months
       OR OLD.version_number IS DISTINCT FROM NEW.version_number
       OR OLD.effective_from IS DISTINCT FROM NEW.effective_from
       OR OLD.configured_by IS DISTINCT FROM NEW.configured_by
       OR OLD.configured_at IS DISTINCT FROM NEW.configured_at
       OR OLD.effective_to IS NOT NULL
       OR NEW.effective_to IS NULL THEN
        RAISE EXCEPTION 'submission deadline policy content is immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER sgi_submission_deadline_policy_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_submission_deadline_policies
FOR EACH ROW EXECUTE FUNCTION sgi_protect_submission_deadline_policy();

ALTER TABLE sgi_submitted_certificates
    ADD COLUMN document_date DATE,
    ADD COLUMN deadline_policy_id TEXT
        REFERENCES sgi_submission_deadline_policies(policy_id),
    ADD COLUMN deadline_policy_version BIGINT,
    ADD COLUMN deadline_months INTEGER,
    ADD COLUMN deadline_date DATE,
    ADD COLUMN submitted_outside_deadline BOOLEAN,
    ADD COLUMN late_submission_justification TEXT,
    ADD CONSTRAINT sgi_submitted_certificate_deadline_snapshot_check CHECK (
        (document_date IS NULL AND deadline_policy_id IS NULL
            AND deadline_policy_version IS NULL AND deadline_months IS NULL
            AND deadline_date IS NULL AND submitted_outside_deadline IS NULL
            AND late_submission_justification IS NULL)
        OR
        (document_date IS NOT NULL AND deadline_policy_id IS NOT NULL
            AND deadline_policy_version >= 1 AND deadline_months BETWEEN 1 AND 120
            AND deadline_date IS NOT NULL AND submitted_outside_deadline IS NOT NULL
            AND (NOT submitted_outside_deadline
                OR char_length(trim(late_submission_justification)) >= 1))
    );

ALTER TABLE sgi_academic_rule_versions
    ADD COLUMN review_note TEXT,
    ADD COLUMN copied_from_rule_version_id TEXT
        REFERENCES sgi_academic_rule_versions(rule_version_id),
    ADD COLUMN inactivated_by TEXT REFERENCES sgi_user_accounts(user_id),
    ADD COLUMN inactivated_at TIMESTAMPTZ;

ALTER TABLE sgi_academic_rule_versions
    DROP CONSTRAINT sgi_academic_rule_versions_status_check,
    ADD CONSTRAINT sgi_academic_rule_versions_status_check CHECK (
        status IN ('PENDING_REVIEW', 'CHANGES_REQUESTED', 'PENDING_ACTIVATION',
                   'ACTIVE', 'SUPERSEDED', 'INACTIVE')
    ),
    DROP CONSTRAINT sgi_academic_rule_versions_activation_check,
    ADD CONSTRAINT sgi_academic_rule_versions_activation_check CHECK (
        (status IN ('PENDING_REVIEW', 'CHANGES_REQUESTED', 'PENDING_ACTIVATION')
            AND activated_by IS NULL AND activated_at IS NULL
            AND inactivated_by IS NULL AND inactivated_at IS NULL)
        OR (status IN ('ACTIVE', 'SUPERSEDED')
            AND activated_by IS NOT NULL AND activated_at IS NOT NULL
            AND inactivated_by IS NULL AND inactivated_at IS NULL)
        OR (status = 'INACTIVE' AND inactivated_by IS NOT NULL
            AND inactivated_at IS NOT NULL)
    );

DROP TRIGGER sgi_academic_rule_versions_immutable_trigger
ON sgi_academic_rule_versions;

CREATE OR REPLACE FUNCTION sgi_protect_academic_rule_version_content()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'published academic rule versions are immutable';
    END IF;
    IF OLD.rule_version_id IS DISTINCT FROM NEW.rule_version_id
       OR OLD.course_id IS DISTINCT FROM NEW.course_id
       OR OLD.grade_id IS DISTINCT FROM NEW.grade_id
       OR OLD.version_number IS DISTINCT FROM NEW.version_number
       OR OLD.checksum IS DISTINCT FROM NEW.checksum
       OR OLD.canonical_content IS DISTINCT FROM NEW.canonical_content
       OR OLD.effective_from IS DISTINCT FROM NEW.effective_from
       OR OLD.effective_to IS DISTINCT FROM NEW.effective_to
       OR OLD.approved_by IS DISTINCT FROM NEW.approved_by
       OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
       OR OLD.copied_from_rule_version_id IS DISTINCT FROM NEW.copied_from_rule_version_id
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'published academic rule version content is immutable';
    END IF;
    IF NOT (
        (OLD.status = 'PENDING_REVIEW' AND NEW.status IN ('PENDING_ACTIVATION', 'CHANGES_REQUESTED'))
        OR (OLD.status = 'CHANGES_REQUESTED' AND NEW.status = 'PENDING_REVIEW')
        OR (OLD.status = 'PENDING_ACTIVATION' AND NEW.status = 'ACTIVE')
        OR (OLD.status = 'ACTIVE' AND NEW.status IN ('SUPERSEDED', 'INACTIVE'))
    ) THEN
        RAISE EXCEPTION 'invalid academic rule version state transition';
    END IF;
    IF NEW.state_version <> OLD.state_version + 1 THEN
        RAISE EXCEPTION 'academic rule version state transition must increment state_version';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER sgi_academic_rule_versions_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_rule_versions
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_rule_version_content();

CREATE TABLE sgi_course_configuration_copies (
    copy_id TEXT PRIMARY KEY,
    source_rule_version_id TEXT NOT NULL
        REFERENCES sgi_academic_rule_versions(rule_version_id),
    destination_course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    destination_grade_id TEXT NOT NULL,
    destination_rule_version_id TEXT NOT NULL UNIQUE
        REFERENCES sgi_academic_rule_versions(rule_version_id),
    copied_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    copied_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_course_configuration_copy_destination_fk
        FOREIGN KEY (destination_grade_id, destination_course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_course_configuration_copy_unique
        UNIQUE (source_rule_version_id, destination_course_id)
);

CREATE FUNCTION sgi_protect_course_configuration_copy()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'course configuration copy provenance is immutable';
END;
$$;

CREATE TRIGGER sgi_course_configuration_copy_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_course_configuration_copies
FOR EACH ROW EXECUTE FUNCTION sgi_protect_course_configuration_copy();

CREATE TABLE sgi_curriculum_migrations (
    migration_id TEXT PRIMARY KEY,
    student_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    previous_grade_id TEXT NOT NULL,
    new_grade_id TEXT NOT NULL,
    justification TEXT NOT NULL,
    performed_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    performed_at TIMESTAMPTZ NOT NULL,
    correlation_id TEXT NOT NULL,
    CONSTRAINT sgi_curriculum_migration_previous_grade_fk
        FOREIGN KEY (previous_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_curriculum_migration_new_grade_fk
        FOREIGN KEY (new_grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_curriculum_migration_direction_check
        CHECK (previous_grade_id <> new_grade_id),
    CONSTRAINT sgi_curriculum_migration_justification_check
        CHECK (char_length(trim(justification)) >= 1),
    CONSTRAINT sgi_curriculum_migration_once_unique UNIQUE (student_user_id)
);

CREATE FUNCTION sgi_protect_curriculum_migration_history()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'curriculum migration history is immutable';
END;
$$;

CREATE TRIGGER sgi_curriculum_migration_history_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_curriculum_migrations
FOR EACH ROW EXECUTE FUNCTION sgi_protect_curriculum_migration_history();
