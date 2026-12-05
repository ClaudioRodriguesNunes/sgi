-- OV1-09: immutable published academic-rule versions and submission-time snapshots.
-- Existing submissions remain nullable by design; no historical backfill is inferred.

CREATE TABLE sgi_academic_rule_versions (
    rule_version_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL,
    grade_id TEXT NOT NULL,
    version_number BIGINT NOT NULL,
    checksum TEXT NOT NULL,
    canonical_content JSONB NOT NULL,
    effective_from TIMESTAMPTZ NOT NULL,
    effective_to TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'PENDING_ACTIVATION',
    state_version BIGINT NOT NULL DEFAULT 1,
    approved_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    approved_at TIMESTAMPTZ NOT NULL,
    activated_by TEXT REFERENCES sgi_user_accounts(user_id),
    activated_at TIMESTAMPTZ,
    superseded_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_rule_versions_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_academic_rule_versions_identity_unique
        UNIQUE (course_id, grade_id, version_number),
    CONSTRAINT sgi_academic_rule_versions_checksum_unique
        UNIQUE (course_id, grade_id, checksum),
    CONSTRAINT sgi_academic_rule_versions_checksum_check
        CHECK (checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT sgi_academic_rule_versions_content_check
        CHECK (jsonb_typeof(canonical_content) = 'object'),
    CONSTRAINT sgi_academic_rule_versions_effective_range_check
        CHECK (effective_to IS NULL OR effective_from < effective_to),
    CONSTRAINT sgi_academic_rule_versions_status_check
        CHECK (status IN ('PENDING_ACTIVATION', 'ACTIVE', 'SUPERSEDED')),
    CONSTRAINT sgi_academic_rule_versions_state_version_check
        CHECK (state_version >= 1),
    CONSTRAINT sgi_academic_rule_versions_activation_check
        CHECK (
            (status = 'PENDING_ACTIVATION' AND activated_by IS NULL AND activated_at IS NULL)
            OR (status IN ('ACTIVE', 'SUPERSEDED') AND activated_by IS NOT NULL AND activated_at IS NOT NULL)
        )
);

CREATE UNIQUE INDEX sgi_academic_rule_versions_one_active_grade_idx
ON sgi_academic_rule_versions (course_id, grade_id)
WHERE status = 'ACTIVE';

CREATE INDEX sgi_academic_rule_versions_history_idx
ON sgi_academic_rule_versions (course_id, grade_id, version_number DESC);

CREATE FUNCTION sgi_protect_academic_rule_version_content()
RETURNS trigger
LANGUAGE plpgsql
AS $$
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
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'published academic rule version content is immutable';
    END IF;
    IF NOT (
        (OLD.status = 'PENDING_ACTIVATION' AND NEW.status = 'ACTIVE')
        OR (OLD.status = 'ACTIVE' AND NEW.status = 'SUPERSEDED')
    ) THEN
        RAISE EXCEPTION 'invalid academic rule version state transition';
    END IF;
    IF OLD.status = 'PENDING_ACTIVATION'
       AND (NEW.activated_by IS NULL OR NEW.activated_at IS NULL
            OR NEW.superseded_at IS NOT NULL) THEN
        RAISE EXCEPTION 'activation attribution is incomplete';
    END IF;
    IF OLD.status = 'ACTIVE'
       AND (OLD.activated_by IS DISTINCT FROM NEW.activated_by
            OR OLD.activated_at IS DISTINCT FROM NEW.activated_at
            OR NEW.superseded_at IS NULL) THEN
        RAISE EXCEPTION 'activation attribution is immutable';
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

ALTER TABLE sgi_submitted_certificates
    ADD COLUMN academic_rule_version_id TEXT,
    ADD COLUMN academic_rule_checksum TEXT,
    ADD COLUMN academic_calculation_snapshot JSONB,
    ADD COLUMN previous_calculation_snapshot JSONB,
    ADD COLUMN recalculation_sequence BIGINT NOT NULL DEFAULT 0,
    ADD CONSTRAINT sgi_submitted_certificates_rule_version_fk
        FOREIGN KEY (academic_rule_version_id)
        REFERENCES sgi_academic_rule_versions(rule_version_id),
    ADD CONSTRAINT sgi_submitted_certificates_rule_binding_all_or_none_check
        CHECK (
            (academic_rule_version_id IS NULL AND academic_rule_checksum IS NULL
                AND academic_calculation_snapshot IS NULL)
            OR (academic_rule_version_id IS NOT NULL AND academic_rule_checksum IS NOT NULL
                AND academic_calculation_snapshot IS NOT NULL)
        ),
    ADD CONSTRAINT sgi_submitted_certificates_rule_checksum_check
        CHECK (academic_rule_checksum IS NULL OR academic_rule_checksum ~ '^[0-9a-f]{64}$'),
    ADD CONSTRAINT sgi_submitted_certificates_calculation_snapshot_check
        CHECK (
            academic_calculation_snapshot IS NULL
            OR (
                jsonb_typeof(academic_calculation_snapshot) = 'object'
                AND academic_calculation_snapshot ?& ARRAY[
                    'schema_version', 'course', 'grade', 'validity', 'category',
                    'subcategory', 'nature', 'calculation_parameters', 'limits',
                    'minimum_required_hours', 'declared_hours', 'calculated_hours',
                    'approved_hours', 'manual_adjustment_hours',
                    'manual_adjustment_justification', 'applied_by_user_id', 'applied_at'
                ]
            )
        ),
    ADD CONSTRAINT sgi_submitted_certificates_recalculation_sequence_check
        CHECK (recalculation_sequence >= 0),
    ADD CONSTRAINT sgi_submitted_certificates_previous_snapshot_check
        CHECK (
            (recalculation_sequence = 0 AND previous_calculation_snapshot IS NULL)
            OR (recalculation_sequence > 0 AND previous_calculation_snapshot IS NOT NULL)
        );

CREATE INDEX sgi_submitted_certificates_rule_version_idx
ON sgi_submitted_certificates (academic_rule_version_id);

CREATE TABLE sgi_certificate_recalculations (
    recalculation_id TEXT PRIMARY KEY,
    certificate_id TEXT NOT NULL REFERENCES sgi_submitted_certificates(certificate_id),
    sequence_number BIGINT NOT NULL,
    previous_rule_version_id TEXT NOT NULL REFERENCES sgi_academic_rule_versions(rule_version_id),
    previous_checksum TEXT NOT NULL,
    previous_snapshot JSONB NOT NULL,
    replacement_rule_version_id TEXT NOT NULL REFERENCES sgi_academic_rule_versions(rule_version_id),
    replacement_checksum TEXT NOT NULL,
    replacement_snapshot JSONB NOT NULL,
    authorized_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    justification TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_certificate_recalculations_sequence_unique
        UNIQUE (certificate_id, sequence_number),
    CONSTRAINT sgi_certificate_recalculations_sequence_check CHECK (sequence_number >= 1),
    CONSTRAINT sgi_certificate_recalculations_checksum_check CHECK (
        previous_checksum ~ '^[0-9a-f]{64}$'
        AND replacement_checksum ~ '^[0-9a-f]{64}$'
    ),
    CONSTRAINT sgi_certificate_recalculations_justification_check
        CHECK (char_length(trim(justification)) >= 1),
    CONSTRAINT sgi_certificate_recalculations_version_change_check
        CHECK (previous_rule_version_id <> replacement_rule_version_id)
);

CREATE FUNCTION sgi_protect_certificate_recalculation_history()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'certificate recalculation history is immutable';
END;
$$;

CREATE TRIGGER sgi_certificate_recalculations_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_certificate_recalculations
FOR EACH ROW EXECUTE FUNCTION sgi_protect_certificate_recalculation_history();
