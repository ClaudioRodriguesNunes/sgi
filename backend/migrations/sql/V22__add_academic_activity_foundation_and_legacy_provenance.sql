-- MC-SGI-AC-001 / PO-001.
-- Additive foundation only: legacy AC/ACEX records remain authoritative for
-- existing readers. No legacy row is mapped to a new activity by inference.

CREATE TABLE sgi_course_reference_policies (
    policy_key TEXT PRIMARY KEY,
    ordinary_create_allowed BOOLEAN NOT NULL,
    ordinary_delete_allowed BOOLEAN NOT NULL,
    source_kind TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_course_reference_policies_key_check
        CHECK (policy_key = 'INSTITUTIONAL_COURSE_REFERENCE'),
    CONSTRAINT sgi_course_reference_policies_source_check
        CHECK (source_kind IN ('INSTITUTIONAL_REFERENCE')),
    CONSTRAINT sgi_course_reference_policies_ordinary_operations_check
        CHECK (NOT ordinary_create_allowed AND NOT ordinary_delete_allowed)
);

INSERT INTO sgi_course_reference_policies (
    policy_key, ordinary_create_allowed, ordinary_delete_allowed, source_kind, created_at
) VALUES (
    'INSTITUTIONAL_COURSE_REFERENCE', FALSE, FALSE, 'INSTITUTIONAL_REFERENCE', NOW()
);

CREATE TABLE sgi_enrollment_course_code_mappings (
    mapping_id TEXT PRIMARY KEY,
    enrollment_course_code TEXT NOT NULL,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    effective_from DATE NOT NULL,
    effective_to DATE,
    source_reference TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_enrollment_course_code_mappings_code_check
        CHECK (enrollment_course_code ~ '^[0-9A-Z]{2,32}$'),
    CONSTRAINT sgi_enrollment_course_code_mappings_range_check
        CHECK (effective_to IS NULL OR effective_from <= effective_to),
    CONSTRAINT sgi_enrollment_course_code_mappings_source_check
        CHECK (char_length(BTRIM(source_reference)) >= 1)
);
CREATE INDEX sgi_enrollment_course_code_mappings_lookup_idx
    ON sgi_enrollment_course_code_mappings (enrollment_course_code, effective_from DESC);

CREATE TABLE sgi_academic_activities (
    activity_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL,
    grade_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    required_hours INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'DRAFT',
    created_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_activities_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_academic_activities_name_check
        CHECK (char_length(BTRIM(name)) BETWEEN 1 AND 160),
    CONSTRAINT sgi_academic_activities_hours_check CHECK (required_hours >= 0),
    CONSTRAINT sgi_academic_activities_state_check
        CHECK (state IN ('DRAFT', 'ACTIVE', 'INACTIVE'))
);
CREATE UNIQUE INDEX sgi_academic_activities_grade_name_unique_idx
    ON sgi_academic_activities (grade_id, LOWER(name));
CREATE INDEX sgi_academic_activities_grade_state_idx
    ON sgi_academic_activities (grade_id, state);

CREATE TABLE sgi_academic_activity_versions (
    activity_version_id TEXT PRIMARY KEY,
    activity_id TEXT NOT NULL REFERENCES sgi_academic_activities(activity_id) ON DELETE RESTRICT,
    version_number BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    checksum TEXT NOT NULL,
    canonical_content JSONB NOT NULL,
    effective_from TIMESTAMPTZ NOT NULL,
    effective_to TIMESTAMPTZ,
    authored_by TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    authored_at TIMESTAMPTZ NOT NULL,
    state_version BIGINT NOT NULL DEFAULT 1,
    CONSTRAINT sgi_academic_activity_versions_identity_unique
        UNIQUE (activity_id, version_number),
    CONSTRAINT sgi_academic_activity_versions_checksum_unique
        UNIQUE (activity_id, checksum),
    CONSTRAINT sgi_academic_activity_versions_checksum_check
        CHECK (checksum ~ '^[0-9a-f]{64}$'),
    CONSTRAINT sgi_academic_activity_versions_content_check
        CHECK (jsonb_typeof(canonical_content) = 'object'),
    CONSTRAINT sgi_academic_activity_versions_range_check
        CHECK (effective_to IS NULL OR effective_from < effective_to),
    CONSTRAINT sgi_academic_activity_versions_status_check
        CHECK (status IN ('DRAFT', 'ACTIVE', 'SUPERSEDED', 'INACTIVE')),
    CONSTRAINT sgi_academic_activity_versions_state_version_check CHECK (state_version >= 1)
);
CREATE UNIQUE INDEX sgi_academic_activity_versions_one_active_idx
    ON sgi_academic_activity_versions (activity_id) WHERE status = 'ACTIVE';

CREATE OR REPLACE FUNCTION sgi_protect_academic_activity_version()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND OLD.status <> 'DRAFT' THEN
        RAISE EXCEPTION 'published academic activity versions are immutable';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.status <> 'DRAFT' AND (
        OLD.activity_id IS DISTINCT FROM NEW.activity_id
        OR OLD.version_number IS DISTINCT FROM NEW.version_number
        OR OLD.checksum IS DISTINCT FROM NEW.checksum
        OR OLD.canonical_content IS DISTINCT FROM NEW.canonical_content
        OR OLD.effective_from IS DISTINCT FROM NEW.effective_from
        OR OLD.effective_to IS DISTINCT FROM NEW.effective_to
        OR OLD.authored_by IS DISTINCT FROM NEW.authored_by
        OR OLD.authored_at IS DISTINCT FROM NEW.authored_at
    ) THEN
        RAISE EXCEPTION 'published academic activity version content is immutable';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$;
CREATE TRIGGER sgi_academic_activity_versions_protected_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_activity_versions
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_activity_version();

CREATE TABLE sgi_academic_activity_taxonomies (
    taxonomy_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    parent_taxonomy_id TEXT REFERENCES sgi_academic_activity_taxonomies(taxonomy_id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_activity_taxonomies_name_check
        CHECK (char_length(BTRIM(name)) BETWEEN 1 AND 160)
);
CREATE UNIQUE INDEX sgi_academic_activity_taxonomies_name_unique_idx
    ON sgi_academic_activity_taxonomies (course_id, COALESCE(parent_taxonomy_id, '__ROOT__'), LOWER(name));

CREATE TABLE sgi_academic_activity_items (
    item_id TEXT PRIMARY KEY,
    activity_version_id TEXT NOT NULL REFERENCES sgi_academic_activity_versions(activity_version_id) ON DELETE RESTRICT,
    taxonomy_id TEXT REFERENCES sgi_academic_activity_taxonomies(taxonomy_id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    description TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_activity_items_name_check
        CHECK (char_length(BTRIM(name)) BETWEEN 1 AND 160)
);
CREATE INDEX sgi_academic_activity_items_version_idx
    ON sgi_academic_activity_items (activity_version_id);

CREATE TABLE sgi_academic_activity_rules (
    activity_rule_id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES sgi_academic_activity_items(item_id) ON DELETE RESTRICT,
    rule_kind TEXT NOT NULL,
    rule_content JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_activity_rules_kind_check
        CHECK (char_length(BTRIM(rule_kind)) BETWEEN 1 AND 80),
    CONSTRAINT sgi_academic_activity_rules_content_check
        CHECK (jsonb_typeof(rule_content) = 'object')
);
CREATE INDEX sgi_academic_activity_rules_item_idx ON sgi_academic_activity_rules (item_id);

CREATE TABLE sgi_academic_activity_global_rules (
    global_rule_id TEXT PRIMARY KEY,
    activity_version_id TEXT NOT NULL REFERENCES sgi_academic_activity_versions(activity_version_id) ON DELETE RESTRICT,
    rule_kind TEXT NOT NULL,
    rule_content JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_activity_global_rules_kind_check
        CHECK (char_length(BTRIM(rule_kind)) BETWEEN 1 AND 80),
    CONSTRAINT sgi_academic_activity_global_rules_content_check
        CHECK (jsonb_typeof(rule_content) = 'object')
);
CREATE INDEX sgi_academic_activity_global_rules_version_idx
    ON sgi_academic_activity_global_rules (activity_version_id);

CREATE TABLE sgi_academic_legacy_provenance (
    provenance_id TEXT PRIMARY KEY,
    legacy_table TEXT NOT NULL,
    legacy_record_id TEXT NOT NULL,
    legacy_nature TEXT,
    compatibility_status TEXT NOT NULL,
    source_snapshot JSONB NOT NULL,
    target_activity_id TEXT REFERENCES sgi_academic_activities(activity_id) ON DELETE RESTRICT,
    recorded_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_legacy_provenance_source_unique UNIQUE (legacy_table, legacy_record_id),
    CONSTRAINT sgi_academic_legacy_provenance_table_check
        CHECK (legacy_table IN ('sgi_curricular_requirements')),
    CONSTRAINT sgi_academic_legacy_provenance_status_check
        CHECK (compatibility_status IN ('PRESERVED_UNMAPPED', 'PENDING_CLASSIFICATION')),
    CONSTRAINT sgi_academic_legacy_provenance_snapshot_check
        CHECK (jsonb_typeof(source_snapshot) = 'object'),
    CONSTRAINT sgi_academic_legacy_provenance_target_check
        CHECK (
            (compatibility_status = 'PRESERVED_UNMAPPED' AND target_activity_id IS NULL)
            OR compatibility_status = 'PENDING_CLASSIFICATION'
        )
);
CREATE INDEX sgi_academic_legacy_provenance_status_idx
    ON sgi_academic_legacy_provenance (compatibility_status, legacy_nature);

INSERT INTO sgi_academic_legacy_provenance (
    provenance_id, legacy_table, legacy_record_id, legacy_nature,
    compatibility_status, source_snapshot, target_activity_id, recorded_at
)
SELECT
    'legacy-requirement-' || requirement_id,
    'sgi_curricular_requirements',
    requirement_id,
    nature,
    'PRESERVED_UNMAPPED',
    jsonb_build_object(
        'requirement_id', requirement_id,
        'grade_id', grade_id,
        'nature', nature,
        'required_hours', required_hours,
        'mandatory', mandatory,
        'active', active,
        'created_at', created_at,
        'updated_at', updated_at
    ),
    NULL,
    NOW()
FROM sgi_curricular_requirements;

CREATE OR REPLACE FUNCTION sgi_protect_academic_activity_delete()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state <> 'DRAFT' THEN
        RAISE EXCEPTION 'only draft academic activities are eligible for deletion';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER sgi_academic_activities_delete_policy_trigger
BEFORE DELETE ON sgi_academic_activities
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_activity_delete();
