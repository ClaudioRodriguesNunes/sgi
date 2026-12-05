-- SGI V0 formal baseline. Flyway version 1.
-- Derived from the governed inventory on 2026-08-30.
-- This migration is immutable after application.

-- Source: backend/app/infrastructure/repositories.py
-- Legacy unit: CREATE_USER_ACCOUNT_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_user_accounts (
    user_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    profile TEXT,
    password_hash TEXT,
    status TEXT NOT NULL,
    active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

-- Legacy unit: CREATE_USER_ACCOUNT_EMAIL_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_user_accounts_email_unique_idx
ON sgi_user_accounts (LOWER(email));

-- Legacy unit: CREATE_PASSWORD_RECOVERY_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_password_recovery_tokens (
    token_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL
);

-- Legacy unit: CREATE_PASSWORD_RECOVERY_USER_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_password_recovery_tokens_user_idx
ON sgi_password_recovery_tokens (user_id);

-- Source: backend/app/infrastructure/audit_repositories.py
-- Legacy unit: CREATE_AUDIT_EVENTS_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_audit_events (
    event_id TEXT PRIMARY KEY,
    actor_kind TEXT NOT NULL,
    actor_user_id TEXT,
    occurred_at TIMESTAMPTZ NOT NULL,
    action_type VARCHAR(80) NOT NULL,
    detail VARCHAR(500) NOT NULL,
    CONSTRAINT sgi_audit_events_actor_kind_check
        CHECK (actor_kind IN ('USER', 'SYSTEM')),
    CONSTRAINT sgi_audit_events_actor_consistency_check
        CHECK (
            (actor_kind = 'USER' AND actor_user_id IS NOT NULL AND BTRIM(actor_user_id) <> '')
            OR (actor_kind = 'SYSTEM' AND actor_user_id IS NULL)
        ),
    CONSTRAINT sgi_audit_events_action_type_check
        CHECK (action_type ~ '^[A-Z][A-Z0-9_]{2,79}$'),
    CONSTRAINT sgi_audit_events_detail_check
        CHECK (BTRIM(detail) <> ''),
    CONSTRAINT sgi_audit_events_actor_user_fk
        FOREIGN KEY (actor_user_id)
        REFERENCES sgi_user_accounts(user_id)
        ON DELETE RESTRICT
);

-- Source: backend/app/infrastructure/academic_repositories.py
-- Legacy unit: CREATE_COURSE_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_courses (
    course_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    code TEXT NOT NULL,
    active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

-- Legacy unit: CREATE_COURSE_CODE_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_courses_code_unique_idx
ON sgi_courses (LOWER(code));

-- Legacy unit: CREATE_CURRICULUM_GRADE_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_curriculum_grades (
    grade_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    name TEXT NOT NULL,
    active BOOLEAN NOT NULL,
    admission_year_start INTEGER,
    admission_year_end INTEGER,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

-- Legacy unit: MIGRATE_CURRICULUM_GRADE_VIGENCY_SQL
ALTER TABLE sgi_curriculum_grades
ADD COLUMN IF NOT EXISTS admission_year_start INTEGER;
ALTER TABLE sgi_curriculum_grades
ADD COLUMN IF NOT EXISTS admission_year_end INTEGER;

-- Legacy unit: CREATE_CURRICULUM_GRADE_COURSE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_curriculum_grades_course_idx
ON sgi_curriculum_grades (course_id);

-- Legacy unit: CREATE_CURRICULUM_GRADE_UNIQUE_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_curriculum_grades_course_name_unique_idx
ON sgi_curriculum_grades (course_id, LOWER(name));

-- Legacy unit: CREATE_CURRICULUM_GRADE_GRADE_COURSE_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_curriculum_grades_grade_course_unique_idx
ON sgi_curriculum_grades (grade_id, course_id);

-- Legacy unit: CREATE_VALIDATOR_COURSE_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_validator_courses (
    assignment_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    can_parameterize_rules BOOLEAN NOT NULL DEFAULT FALSE,
    active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

-- Legacy unit: CREATE_VALIDATOR_COURSE_UNIQUE_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_validator_courses_user_course_unique_idx
ON sgi_validator_courses (user_id, course_id);

-- Legacy unit: CREATE_VALIDATOR_COURSE_USER_ACTIVE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_validator_courses_user_active_idx
ON sgi_validator_courses (user_id, active);

-- Legacy unit: CREATE_VALIDATOR_COURSE_COURSE_ACTIVE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_validator_courses_course_active_idx
ON sgi_validator_courses (course_id, active);

-- Legacy unit: CREATE_ACADEMIC_PROFILE_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_academic_profiles (
    profile_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    grade_id TEXT NOT NULL REFERENCES sgi_curriculum_grades(grade_id),
    enrollment TEXT NOT NULL,
    current_period INTEGER NOT NULL,
    academic_status TEXT NOT NULL,
    admission_year INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_academic_profiles_period_check
        CHECK (current_period >= 1 AND current_period <= 20),
    CONSTRAINT sgi_academic_profiles_admission_year_check
        CHECK (admission_year >= 1950 AND admission_year <= 2100)
);

-- Legacy unit: CREATE_ACADEMIC_PROFILE_USER_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_academic_profiles_user_unique_idx
ON sgi_academic_profiles (user_id);

-- Legacy unit: CREATE_ACADEMIC_PROFILE_ENROLLMENT_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_academic_profiles_enrollment_unique_idx
ON sgi_academic_profiles (LOWER(enrollment));

-- Legacy unit: CREATE_ACADEMIC_PROFILE_GRADE_COURSE_FK_SQL
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_academic_profiles_grade_course_fk'
          AND conrelid = 'sgi_academic_profiles'::regclass
    ) THEN
        ALTER TABLE sgi_academic_profiles
        ADD CONSTRAINT sgi_academic_profiles_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id);
    END IF;
END $$;

-- Legacy unit: CREATE_CURRICULAR_REQUIREMENT_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_curricular_requirements (
    requirement_id TEXT PRIMARY KEY,
    grade_id TEXT NOT NULL REFERENCES sgi_curriculum_grades(grade_id),
    nature TEXT NOT NULL,
    required_hours INTEGER NOT NULL,
    mandatory BOOLEAN NOT NULL,
    active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_curricular_requirements_nature_check
        CHECK (nature IN ('AC', 'ACEX')),
    CONSTRAINT sgi_curricular_requirements_required_hours_check
        CHECK (required_hours >= 0)
);

-- Legacy unit: CREATE_CURRICULAR_REQUIREMENT_GRADE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_curricular_requirements_grade_idx
ON sgi_curricular_requirements (grade_id);

-- Legacy unit: CREATE_CURRICULAR_REQUIREMENT_UNIQUE_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_curricular_requirements_grade_nature_unique_idx
ON sgi_curricular_requirements (grade_id, nature);

-- Legacy unit: CREATE_ACTIVITY_CATEGORY_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_activity_categories (
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    category_id TEXT NOT NULL,
    name TEXT NOT NULL,
    nature TEXT NOT NULL,
    description TEXT,
    active BOOLEAN NOT NULL,
    requires_manual_review BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_activity_categories_pk
        PRIMARY KEY (course_id, category_id),
    CONSTRAINT sgi_activity_categories_identity_nature_unique
        UNIQUE (course_id, category_id, nature),
    CONSTRAINT sgi_activity_categories_nature_check
        CHECK (nature IN ('AC', 'ACEX')),
    CONSTRAINT sgi_activity_categories_id_check
        CHECK (char_length(category_id) >= 1 AND char_length(category_id) <= 80),
    CONSTRAINT sgi_activity_categories_name_check
        CHECK (char_length(name) >= 1 AND char_length(name) <= 160)
);

-- Legacy unit: CREATE_ACTIVITY_SUBCATEGORY_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_activity_subcategories (
    course_id TEXT NOT NULL,
    category_id TEXT NOT NULL,
    subcategory_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_activity_subcategories_pk
        PRIMARY KEY (course_id, category_id, subcategory_id),
    CONSTRAINT sgi_activity_subcategories_category_fk
        FOREIGN KEY (course_id, category_id)
        REFERENCES sgi_activity_categories(course_id, category_id),
    CONSTRAINT sgi_activity_subcategories_id_check
        CHECK (
            char_length(subcategory_id) >= 1
            AND char_length(subcategory_id) <= 80
        ),
    CONSTRAINT sgi_activity_subcategories_name_check
        CHECK (char_length(name) >= 1 AND char_length(name) <= 160)
);

-- Legacy unit: CREATE_CURRICULAR_RULE_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_curricular_rules (
    rule_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL,
    grade_id TEXT NOT NULL REFERENCES sgi_curriculum_grades(grade_id),
    nature TEXT NOT NULL,
    category_id TEXT NOT NULL,
    subtype TEXT,
    admission_year_start INTEGER,
    admission_year_end INTEGER,
    limit_type TEXT NOT NULL,
    limit_hours INTEGER NOT NULL,
    limit_unit TEXT NOT NULL DEFAULT 'HOURS',
    requires_formal_proof BOOLEAN NOT NULL DEFAULT TRUE,
    allows_unlisted BOOLEAN NOT NULL DEFAULT FALSE,
    active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_curricular_rules_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    CONSTRAINT sgi_curricular_rules_category_nature_fk
        FOREIGN KEY (course_id, category_id, nature)
        REFERENCES sgi_activity_categories(course_id, category_id, nature),
    CONSTRAINT sgi_curricular_rules_subcategory_fk
        FOREIGN KEY (course_id, category_id, subtype)
        REFERENCES sgi_activity_subcategories(
            course_id,
            category_id,
            subcategory_id
        ),
    CONSTRAINT sgi_curricular_rules_nature_check
        CHECK (nature IN ('AC', 'ACEX')),
    CONSTRAINT sgi_curricular_rules_category_id_check
        CHECK (char_length(category_id) >= 1 AND char_length(category_id) <= 80),
    CONSTRAINT sgi_curricular_rules_limit_type_check
        CHECK (limit_type IN ('OCCURRENCE', 'SEMESTER', 'TOTAL_CATEGORY', 'EQUIVALENCE')),
    CONSTRAINT sgi_curricular_rules_limit_hours_check
        CHECK (limit_hours >= 0),
    CONSTRAINT sgi_curricular_rules_limit_unit_check
        CHECK (limit_unit IN ('HOURS', 'UNIT')),
    CONSTRAINT sgi_curricular_rules_admission_year_range_check
        CHECK (
            admission_year_start IS NULL
            OR admission_year_end IS NULL
            OR admission_year_start <= admission_year_end
        )
);

-- Legacy unit: MIGRATE_CURRICULAR_RULE_CATEGORY_ID_SQL
ALTER TABLE sgi_curricular_rules
ADD COLUMN IF NOT EXISTS category_id TEXT;

ALTER TABLE sgi_curricular_rules
ADD COLUMN IF NOT EXISTS course_id TEXT;

ALTER TABLE sgi_curricular_rules
ADD COLUMN IF NOT EXISTS limit_unit TEXT NOT NULL DEFAULT 'HOURS';

ALTER TABLE sgi_curricular_rules
ADD COLUMN IF NOT EXISTS requires_formal_proof BOOLEAN NOT NULL DEFAULT TRUE;

ALTER TABLE sgi_curricular_rules
ADD COLUMN IF NOT EXISTS allows_unlisted BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE sgi_curricular_rules
SET category_id = nature
WHERE category_id IS NULL;

UPDATE sgi_curricular_rules AS rule
SET course_id = grade.course_id
FROM sgi_curriculum_grades AS grade
WHERE rule.grade_id = grade.grade_id
  AND rule.course_id IS NULL;

UPDATE sgi_curricular_rules
SET subtype = NULL
WHERE subtype IS NOT NULL
  AND BTRIM(subtype) = '';

ALTER TABLE sgi_curricular_rules
ALTER COLUMN category_id SET NOT NULL;

ALTER TABLE sgi_curricular_rules
ALTER COLUMN course_id SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_curricular_rules_category_id_check'
          AND conrelid = 'sgi_curricular_rules'::regclass
    ) THEN
        ALTER TABLE sgi_curricular_rules
        ADD CONSTRAINT sgi_curricular_rules_category_id_check
        CHECK (char_length(category_id) >= 1 AND char_length(category_id) <= 80);
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_curricular_rules_limit_unit_check'
          AND conrelid = 'sgi_curricular_rules'::regclass
    ) THEN
        ALTER TABLE sgi_curricular_rules
        ADD CONSTRAINT sgi_curricular_rules_limit_unit_check
        CHECK (limit_unit IN ('HOURS'));
    END IF;
END $$;

-- Legacy unit: MIGRATE_CURRICULAR_RULE_LIMIT_CHECKS_SQL
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sgi_curricular_rules_limit_type_check'
          AND conrelid = 'sgi_curricular_rules'::regclass
    ) THEN
        ALTER TABLE sgi_curricular_rules DROP CONSTRAINT sgi_curricular_rules_limit_type_check;
    END IF;
    ALTER TABLE sgi_curricular_rules ADD CONSTRAINT sgi_curricular_rules_limit_type_check
        CHECK (limit_type IN ('OCCURRENCE', 'SEMESTER', 'TOTAL_CATEGORY', 'EQUIVALENCE'));
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sgi_curricular_rules_limit_unit_check'
          AND conrelid = 'sgi_curricular_rules'::regclass
    ) THEN
        ALTER TABLE sgi_curricular_rules DROP CONSTRAINT sgi_curricular_rules_limit_unit_check;
    END IF;
    ALTER TABLE sgi_curricular_rules ADD CONSTRAINT sgi_curricular_rules_limit_unit_check
        CHECK (limit_unit IN ('HOURS', 'UNIT'));
END $$;

-- Legacy unit: CREATE_CERTIFICATE_METADATA_DRAFT_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_certificate_metadata_drafts (
    metadata_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    profile_id TEXT NOT NULL REFERENCES sgi_academic_profiles(profile_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    grade_id TEXT NOT NULL REFERENCES sgi_curriculum_grades(grade_id),
    category_id TEXT NOT NULL,
    category_nature TEXT NOT NULL,
    subtype TEXT,
    activity_title TEXT NOT NULL,
    declared_hours INTEGER NOT NULL,
    realization_month INTEGER NOT NULL,
    realization_year INTEGER NOT NULL,
    reference_semester TEXT NOT NULL,
    responsible_institution TEXT NOT NULL,
    proof_type TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_certificate_metadata_drafts_category_nature_fk
        FOREIGN KEY (course_id, category_id, category_nature)
        REFERENCES sgi_activity_categories(course_id, category_id, nature),
    CONSTRAINT sgi_certificate_metadata_drafts_subcategory_fk
        FOREIGN KEY (course_id, category_id, subtype)
        REFERENCES sgi_activity_subcategories(
            course_id,
            category_id,
            subcategory_id
        ),
    CONSTRAINT sgi_certificate_metadata_drafts_category_check
        CHECK (category_nature IN ('AC', 'ACEX')),
    CONSTRAINT sgi_certificate_metadata_drafts_category_id_check
        CHECK (char_length(category_id) >= 1 AND char_length(category_id) <= 80),
    CONSTRAINT sgi_certificate_metadata_drafts_hours_check
        CHECK (declared_hours >= 1 AND declared_hours <= 1000),
    CONSTRAINT sgi_certificate_metadata_drafts_month_check
        CHECK (realization_month >= 1 AND realization_month <= 12),
    CONSTRAINT sgi_certificate_metadata_drafts_year_check
        CHECK (realization_year >= 1950 AND realization_year <= 2100),
    CONSTRAINT sgi_certificate_metadata_drafts_status_check
        CHECK (status IN ('METADADOS_PREENCHIDOS'))
);

-- Legacy unit: MIGRATE_CERTIFICATE_METADATA_CATEGORY_ID_SQL
ALTER TABLE sgi_certificate_metadata_drafts
ADD COLUMN IF NOT EXISTS category_id TEXT;

UPDATE sgi_certificate_metadata_drafts
SET category_id = category_nature
WHERE category_id IS NULL;

UPDATE sgi_certificate_metadata_drafts
SET subtype = NULL
WHERE subtype IS NOT NULL
  AND BTRIM(subtype) = '';

ALTER TABLE sgi_certificate_metadata_drafts
ALTER COLUMN category_id SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_certificate_metadata_drafts_category_id_check'
          AND conrelid = 'sgi_certificate_metadata_drafts'::regclass
    ) THEN
        ALTER TABLE sgi_certificate_metadata_drafts
        ADD CONSTRAINT sgi_certificate_metadata_drafts_category_id_check
        CHECK (char_length(category_id) >= 1 AND char_length(category_id) <= 80);
    END IF;
END $$;

-- Legacy unit: MIGRATE_CERTIFICATE_METADATA_REGULATORY_CONTEXT_SQL
ALTER TABLE sgi_certificate_metadata_drafts
ADD COLUMN IF NOT EXISTS unit_count INTEGER;
ALTER TABLE sgi_certificate_metadata_drafts
ADD COLUMN IF NOT EXISTS potential_hours INTEGER;
ALTER TABLE sgi_certificate_metadata_drafts
ADD COLUMN IF NOT EXISTS potential_rule TEXT;

-- Legacy unit: BACKFILL_ACTIVITY_CATEGORIES_SQL
DO $$
BEGIN
    IF EXISTS (
        WITH category_source AS (
            SELECT
                course_id,
                category_id,
                nature
            FROM sgi_curricular_rules
            UNION ALL
            SELECT
                course_id,
                category_id,
                category_nature AS nature
            FROM sgi_certificate_metadata_drafts
        )
        SELECT 1
        FROM category_source
        GROUP BY course_id, category_id
        HAVING COUNT(DISTINCT nature) > 1
    ) THEN
        RAISE EXCEPTION USING
            MESSAGE = 'Conflito de natureza no backfill de categorias do SGI.';
    END IF;
END $$;

WITH category_source AS (
    SELECT
        course_id,
        category_id,
        nature,
        active
    FROM sgi_curricular_rules
    UNION ALL
    SELECT
        course_id,
        category_id,
        category_nature AS nature,
        FALSE AS active
    FROM sgi_certificate_metadata_drafts
)
INSERT INTO sgi_activity_categories (
    course_id,
    category_id,
    name,
    nature,
    description,
    active,
    requires_manual_review,
    created_at,
    updated_at
)
SELECT
    course_id,
    category_id,
    CASE category_id
        WHEN 'AC' THEN 'Atividades Complementares'
        WHEN 'ACEX' THEN 'Atividades Complementares de Extensão'
        ELSE category_id
    END,
    nature,
    NULL,
    BOOL_OR(active),
    FALSE,
    NOW(),
    NOW()
FROM category_source
GROUP BY course_id, category_id, nature
ON CONFLICT (course_id, category_id) DO NOTHING;

-- Legacy unit: BACKFILL_ACTIVITY_SUBCATEGORIES_SQL
WITH subcategory_source AS (
    SELECT
        course_id,
        category_id,
        subtype AS subcategory_id,
        active
    FROM sgi_curricular_rules
    WHERE subtype IS NOT NULL
    UNION ALL
    SELECT
        course_id,
        category_id,
        subtype AS subcategory_id,
        FALSE AS active
    FROM sgi_certificate_metadata_drafts
    WHERE subtype IS NOT NULL
)
INSERT INTO sgi_activity_subcategories (
    course_id,
    category_id,
    subcategory_id,
    name,
    description,
    active,
    created_at,
    updated_at
)
SELECT
    course_id,
    category_id,
    subcategory_id,
    subcategory_id,
    NULL,
    BOOL_OR(active),
    NOW(),
    NOW()
FROM subcategory_source
GROUP BY course_id, category_id, subcategory_id
ON CONFLICT (course_id, category_id, subcategory_id) DO NOTHING;

-- Legacy unit: CREATE_ACTIVITY_CATEGORY_NAME_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_activity_categories_course_nature_name_unique_idx
ON sgi_activity_categories (course_id, nature, LOWER(name));

-- Legacy unit: CREATE_ACTIVITY_CATEGORY_ACTIVE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_activity_categories_course_active_idx
ON sgi_activity_categories (course_id, active, nature);

-- Legacy unit: CREATE_ACTIVITY_SUBCATEGORY_NAME_INDEX_SQL
CREATE UNIQUE INDEX IF NOT EXISTS sgi_activity_subcategories_category_name_unique_idx
ON sgi_activity_subcategories (course_id, category_id, LOWER(name));

-- Legacy unit: CREATE_ACTIVITY_SUBCATEGORY_ACTIVE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_activity_subcategories_category_active_idx
ON sgi_activity_subcategories (course_id, category_id, active);

-- Legacy unit: CREATE_CURRICULAR_RULE_RELATIONSHIPS_SQL
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sgi_curricular_rules_grade_course_fk'
          AND conrelid = 'sgi_curricular_rules'::regclass
    ) THEN
        ALTER TABLE sgi_curricular_rules
        ADD CONSTRAINT sgi_curricular_rules_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sgi_curricular_rules_category_nature_fk'
          AND conrelid = 'sgi_curricular_rules'::regclass
    ) THEN
        ALTER TABLE sgi_curricular_rules
        ADD CONSTRAINT sgi_curricular_rules_category_nature_fk
        FOREIGN KEY (course_id, category_id, nature)
        REFERENCES sgi_activity_categories(course_id, category_id, nature);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sgi_curricular_rules_subcategory_fk'
          AND conrelid = 'sgi_curricular_rules'::regclass
    ) THEN
        ALTER TABLE sgi_curricular_rules
        ADD CONSTRAINT sgi_curricular_rules_subcategory_fk
        FOREIGN KEY (course_id, category_id, subtype)
        REFERENCES sgi_activity_subcategories(
            course_id,
            category_id,
            subcategory_id
        );
    END IF;
END $$;

-- Legacy unit: CREATE_CURRICULAR_RULE_GRADE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_curricular_rules_grade_idx
ON sgi_curricular_rules (grade_id, course_id, nature, category_id, active);

-- Legacy unit: CREATE_CURRICULAR_RULE_CONTEXT_INDEX_SQL
DROP INDEX IF EXISTS sgi_curricular_rules_context_unique_idx;

CREATE UNIQUE INDEX sgi_curricular_rules_context_unique_idx
ON sgi_curricular_rules (
    course_id,
    grade_id,
    nature,
    category_id,
    COALESCE(subtype, ''),
    limit_type,
    COALESCE(admission_year_start, -1),
    COALESCE(admission_year_end, -1)
);

-- Legacy unit: CREATE_CERTIFICATE_METADATA_DRAFT_USER_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_certificate_metadata_drafts_user_idx
ON sgi_certificate_metadata_drafts (user_id);

-- Legacy unit: CREATE_CERTIFICATE_METADATA_DRAFT_PROFILE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_certificate_metadata_drafts_profile_idx
ON sgi_certificate_metadata_drafts (profile_id);

-- Legacy unit: CREATE_CERTIFICATE_METADATA_DRAFT_GRADE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_certificate_metadata_drafts_grade_idx
ON sgi_certificate_metadata_drafts (grade_id);

-- Legacy unit: CREATE_CERTIFICATE_METADATA_CATEGORY_RELATIONSHIPS_SQL
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sgi_certificate_metadata_drafts_category_nature_fk'
          AND conrelid = 'sgi_certificate_metadata_drafts'::regclass
    ) THEN
        ALTER TABLE sgi_certificate_metadata_drafts
        ADD CONSTRAINT sgi_certificate_metadata_drafts_category_nature_fk
        FOREIGN KEY (course_id, category_id, category_nature)
        REFERENCES sgi_activity_categories(course_id, category_id, nature);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'sgi_certificate_metadata_drafts_subcategory_fk'
          AND conrelid = 'sgi_certificate_metadata_drafts'::regclass
    ) THEN
        ALTER TABLE sgi_certificate_metadata_drafts
        ADD CONSTRAINT sgi_certificate_metadata_drafts_subcategory_fk
        FOREIGN KEY (course_id, category_id, subtype)
        REFERENCES sgi_activity_subcategories(
            course_id,
            category_id,
            subcategory_id
        );
    END IF;
END $$;

-- Legacy unit: CREATE_CERTIFICATE_METADATA_DRAFT_GRADE_COURSE_FK_SQL
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_certificate_metadata_drafts_grade_course_fk'
          AND conrelid = 'sgi_certificate_metadata_drafts'::regclass
    ) THEN
        ALTER TABLE sgi_certificate_metadata_drafts
        ADD CONSTRAINT sgi_certificate_metadata_drafts_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id);
    END IF;
END $$;

-- Legacy unit: CREATE_CERTIFICATE_FILE_REFERENCE_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_certificate_file_references (
    file_id TEXT PRIMARY KEY,
    metadata_id TEXT NOT NULL REFERENCES sgi_certificate_metadata_drafts(metadata_id),
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    extension TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mime_type TEXT NOT NULL,
    uploaded_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_certificate_file_references_metadata_unique UNIQUE (metadata_id),
    CONSTRAINT sgi_certificate_file_references_extension_check
        CHECK (extension IN ('pdf', 'jpg', 'jpeg', 'png')),
    CONSTRAINT sgi_certificate_file_references_size_check
        CHECK (size_bytes >= 1)
);

-- Legacy unit: CREATE_CERTIFICATE_FILE_REFERENCE_USER_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_certificate_file_references_user_idx
ON sgi_certificate_file_references (user_id);

-- Legacy unit: CREATE_SUBMITTED_CERTIFICATE_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_submitted_certificates (
    certificate_id TEXT PRIMARY KEY,
    metadata_id TEXT NOT NULL REFERENCES sgi_certificate_metadata_drafts(metadata_id),
    file_id TEXT NOT NULL REFERENCES sgi_certificate_file_references(file_id),
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    profile_id TEXT NOT NULL REFERENCES sgi_academic_profiles(profile_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    grade_id TEXT NOT NULL REFERENCES sgi_curriculum_grades(grade_id),
    docente_status TEXT NOT NULL,
    institutional_status TEXT NOT NULL,
    homologated_hours INTEGER NOT NULL DEFAULT 0,
    decision_justification TEXT,
    decision_author_user_id TEXT REFERENCES sgi_user_accounts(user_id),
    decided_at TIMESTAMPTZ,
    submitted_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_submitted_certificates_metadata_unique UNIQUE (metadata_id),
    CONSTRAINT sgi_submitted_certificates_file_unique UNIQUE (file_id),
    CONSTRAINT sgi_submitted_certificates_docente_status_check
        CHECK (
            docente_status IN (
                'SUBMETIDO',
                'EM_ANALISE',
                'DEVOLVIDO_PARA_CORRECAO',
                'VALIDADO',
                'VALIDADO_PARCIAL',
                'RECUSADO',
                'DUPLICADO',
                'REDUNDANTE',
                'ARQUIVADO'
            )
        ),
    CONSTRAINT sgi_submitted_certificates_institutional_status_check
        CHECK (
            institutional_status IN (
                'SEM_ENCAMINHAMENTO_INSTITUCIONAL',
                'ENCAMINHADO_PARA_TRAMITACAO',
                'AGUARDANDO_CONFIRMACAO_IDUFF',
                'CONFIRMADO_ACADEMICAMENTE'
            )
        ),
    CONSTRAINT sgi_submitted_certificates_homologated_hours_check
        CHECK (homologated_hours >= 0 AND homologated_hours <= 1000)
);

-- Legacy unit: ALTER_SUBMITTED_CERTIFICATE_HOMOLOGATED_HOURS_SQL
ALTER TABLE sgi_submitted_certificates
ADD COLUMN IF NOT EXISTS homologated_hours INTEGER NOT NULL DEFAULT 0;

-- Legacy unit: ALTER_SUBMITTED_CERTIFICATE_DECISION_METADATA_SQL
ALTER TABLE sgi_submitted_certificates
ADD COLUMN IF NOT EXISTS decision_justification TEXT;

ALTER TABLE sgi_submitted_certificates
ADD COLUMN IF NOT EXISTS decision_author_user_id TEXT REFERENCES sgi_user_accounts(user_id);

ALTER TABLE sgi_submitted_certificates
ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ;

ALTER TABLE sgi_submitted_certificates
ADD COLUMN IF NOT EXISTS final_category_id TEXT;

ALTER TABLE sgi_submitted_certificates
ADD COLUMN IF NOT EXISTS final_subtype TEXT;

-- Legacy unit: MIGRATE_SUBMITTED_CERTIFICATE_DOCENTE_STATUS_CHECK_SQL
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_submitted_certificates_docente_status_check'
          AND conrelid = 'sgi_submitted_certificates'::regclass
    ) THEN
        ALTER TABLE sgi_submitted_certificates
        DROP CONSTRAINT sgi_submitted_certificates_docente_status_check;
    END IF;

    ALTER TABLE sgi_submitted_certificates
    ADD CONSTRAINT sgi_submitted_certificates_docente_status_check
    CHECK (
        docente_status IN (
            'SUBMETIDO',
            'EM_ANALISE',
            'DEVOLVIDO_PARA_CORRECAO',
            'VALIDADO',
            'VALIDADO_PARCIAL',
            'RECUSADO',
            'DUPLICADO',
            'REDUNDANTE',
            'ARQUIVADO'
        )
    );
END $$;

-- Legacy unit: MIGRATE_SUBMITTED_CERTIFICATE_HOMOLOGATED_HOURS_CHECK_SQL
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_submitted_certificates_homologated_hours_check'
          AND conrelid = 'sgi_submitted_certificates'::regclass
    ) THEN
        ALTER TABLE sgi_submitted_certificates
        ADD CONSTRAINT sgi_submitted_certificates_homologated_hours_check
        CHECK (homologated_hours >= 0 AND homologated_hours <= 1000);
    END IF;
END $$;

-- Legacy unit: MIGRATE_SUBMITTED_CERTIFICATE_INSTITUTIONAL_STATUS_CHECK_SQL
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_submitted_certificates_institutional_status_check'
          AND conrelid = 'sgi_submitted_certificates'::regclass
    ) THEN
        ALTER TABLE sgi_submitted_certificates
        DROP CONSTRAINT sgi_submitted_certificates_institutional_status_check;
    END IF;

    ALTER TABLE sgi_submitted_certificates
    ADD CONSTRAINT sgi_submitted_certificates_institutional_status_check
    CHECK (
        institutional_status IN (
            'SEM_ENCAMINHAMENTO_INSTITUCIONAL',
            'ENCAMINHADO_PARA_TRAMITACAO',
            'AGUARDANDO_CONFIRMACAO_IDUFF',
            'CONFIRMADO_ACADEMICAMENTE'
        )
    );
END $$;

-- Legacy unit: CREATE_SUBMITTED_CERTIFICATE_USER_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_submitted_certificates_user_idx
ON sgi_submitted_certificates (user_id);

-- Legacy unit: CREATE_SUBMITTED_CERTIFICATE_DOCENTE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_submitted_certificates_docente_status_idx
ON sgi_submitted_certificates (docente_status);

-- Legacy unit: CREATE_CERTIFICATE_STATUS_HISTORY_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_certificate_status_history (
    history_id TEXT PRIMARY KEY,
    certificate_id TEXT NOT NULL REFERENCES sgi_submitted_certificates(certificate_id),
    status_type TEXT NOT NULL,
    previous_value TEXT,
    new_value TEXT NOT NULL,
    responsible_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    reason TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL,
    homologated_hours INTEGER,
    CONSTRAINT sgi_certificate_status_history_status_type_check
        CHECK (status_type IN ('docente')),
    CONSTRAINT sgi_certificate_status_history_previous_value_check
        CHECK (
            previous_value IS NULL
            OR previous_value IN (
                'SUBMETIDO',
                'EM_ANALISE',
                'DEVOLVIDO_PARA_CORRECAO',
                'VALIDADO',
                'VALIDADO_PARCIAL',
                'RECUSADO',
                'DUPLICADO',
                'REDUNDANTE',
                'ARQUIVADO'
            )
        ),
    CONSTRAINT sgi_certificate_status_history_new_value_check
        CHECK (
            new_value IN (
                'SUBMETIDO',
                'EM_ANALISE',
                'DEVOLVIDO_PARA_CORRECAO',
                'VALIDADO',
                'VALIDADO_PARCIAL',
                'RECUSADO',
                'DUPLICADO',
                'REDUNDANTE',

                'ARQUIVADO'
            )
        ),
    CONSTRAINT sgi_certificate_status_history_reason_check
        CHECK (char_length(reason) >= 1 AND char_length(reason) <= 2000),
    CONSTRAINT sgi_certificate_status_history_homologated_hours_check
        CHECK (
            (
                new_value IN ('VALIDADO', 'VALIDADO_PARCIAL')
                AND homologated_hours IS NOT NULL
                AND homologated_hours >= 1
                AND homologated_hours <= 1000
            )
            OR (
                new_value NOT IN ('VALIDADO', 'VALIDADO_PARCIAL')
                AND homologated_hours IS NULL
            )
        )
);

-- Legacy unit: MIGRATE_CERTIFICATE_STATUS_HISTORY_REGULATORY_CONTEXT_SQL
ALTER TABLE sgi_certificate_status_history
ADD COLUMN IF NOT EXISTS final_category_id TEXT;
ALTER TABLE sgi_certificate_status_history
ADD COLUMN IF NOT EXISTS final_subtype TEXT;

-- Legacy unit: CREATE_CERTIFICATE_STATUS_HISTORY_CERTIFICATE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_certificate_status_history_certificate_idx
ON sgi_certificate_status_history (certificate_id, changed_at DESC);

-- Legacy unit: CREATE_INSTITUTIONAL_FORWARDING_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_institutional_forwardings (
    forwarding_id TEXT PRIMARY KEY,
    certificate_id TEXT NOT NULL REFERENCES sgi_submitted_certificates(certificate_id),
    responsible_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    protocol_reference TEXT,
    forwarded_at DATE NOT NULL,
    registered_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL,
    CONSTRAINT sgi_institutional_forwardings_protocol_check
        CHECK (
            protocol_reference IS NULL
            OR (
                char_length(protocol_reference) >= 3
                AND char_length(protocol_reference) <= 120
            )
        ),
    CONSTRAINT sgi_institutional_forwardings_status_check
        CHECK (
            status IN (
                'ENCAMINHADO_PARA_TRAMITACAO',
                'AGUARDANDO_CONFIRMACAO_IDUFF',
                'CONFIRMADO_ACADEMICAMENTE'
            )
        )
);

-- Legacy unit: MIGRATE_INSTITUTIONAL_FORWARDINGS_STATUS_CHECK_SQL
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'sgi_institutional_forwardings_status_check'
          AND conrelid = 'sgi_institutional_forwardings'::regclass
    ) THEN
        ALTER TABLE sgi_institutional_forwardings
        DROP CONSTRAINT sgi_institutional_forwardings_status_check;
    END IF;

    ALTER TABLE sgi_institutional_forwardings
    ADD CONSTRAINT sgi_institutional_forwardings_status_check
    CHECK (
        status IN (
            'ENCAMINHADO_PARA_TRAMITACAO',
            'AGUARDANDO_CONFIRMACAO_IDUFF',
            'CONFIRMADO_ACADEMICAMENTE'
        )
    );
END $$;

-- Legacy unit: CREATE_INSTITUTIONAL_FORWARDING_CERTIFICATE_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_institutional_forwardings_certificate_idx
ON sgi_institutional_forwardings (certificate_id, registered_at DESC);

-- Source: backend/app/infrastructure/notification_repositories.py
-- Legacy unit: CREATE_NOTIFICATION_EVENTS_TABLE_SQL
CREATE TABLE IF NOT EXISTS sgi_notification_events (
    notification_id TEXT PRIMARY KEY,
    recipient_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    event_type TEXT NOT NULL,
    channel TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    related_entity_type TEXT,
    related_entity_id TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_notification_events_channel_check
        CHECK (channel IN ('INTERNAL')),
    CONSTRAINT sgi_notification_events_type_check
        CHECK (
            event_type IN (
                'ACCOUNT_CREATED',
                'CERTIFICATE_SUBMITTED',
                'DOCENTE_STATUS_CHANGED',
                'INSTITUTIONAL_STATUS_CHANGED',
                'CERTIFICATE_REFUSED',
                'WORKLOAD_ALERT'
            )
        )
);

-- Legacy unit: CREATE_NOTIFICATION_EVENTS_RECIPIENT_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_notification_events_recipient_idx
ON sgi_notification_events (recipient_user_id, created_at DESC);

-- Legacy unit: CREATE_NOTIFICATION_EVENTS_RELATED_INDEX_SQL
CREATE INDEX IF NOT EXISTS sgi_notification_events_related_idx
ON sgi_notification_events (related_entity_type, related_entity_id);

-- Governed V0 reference seed. ACEX is preserved and inactive.
INSERT INTO sgi_courses (
    course_id, name, code, active, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'Ciência da Computação', 'CCOMP',
    TRUE, NOW(), NOW()
)
ON CONFLICT (course_id) DO NOTHING;

INSERT INTO sgi_curriculum_grades (
    grade_id, course_id, name, active,
    admission_year_start, admission_year_end, created_at, updated_at
) VALUES (
    'grade-ciencia-computacao-v0', 'curso-ciencia-computacao', 'Grade anterior a 2023', TRUE,
    NULL, 2022, NOW(), NOW()
)
ON CONFLICT (grade_id) DO UPDATE SET
    name = EXCLUDED.name,
    active = TRUE,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    updated_at = NOW();

INSERT INTO sgi_curricular_requirements (
    requirement_id, grade_id, nature, required_hours,
    mandatory, active, created_at, updated_at
) VALUES (
    'req-grade-ciencia-computacao-v0-ac', 'grade-ciencia-computacao-v0', 'AC', 32,
    TRUE, TRUE, NOW(), NOW()
)
ON CONFLICT (grade_id, nature) DO UPDATE SET
    required_hours = 32,
    mandatory = TRUE,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curriculum_grades (
    grade_id, course_id, name, active,
    admission_year_start, admission_year_end, created_at, updated_at
) VALUES (
    'grade-ciencia-computacao-2023', 'curso-ciencia-computacao', 'Grade a partir de 2023.1', TRUE,
    2023, NULL, NOW(), NOW()
)
ON CONFLICT (grade_id) DO UPDATE SET
    name = EXCLUDED.name,
    active = TRUE,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    updated_at = NOW();

INSERT INTO sgi_curricular_requirements (
    requirement_id, grade_id, nature, required_hours,
    mandatory, active, created_at, updated_at
) VALUES (
    'req-grade-ciencia-computacao-2023-ac', 'grade-ciencia-computacao-2023', 'AC', 32,
    TRUE, TRUE, NOW(), NOW()
)
ON CONFLICT (grade_id, nature) DO UPDATE SET
    required_hours = 32,
    mandatory = TRUE,
    active = TRUE,
    updated_at = NOW();

UPDATE sgi_curricular_requirements SET active = FALSE, updated_at = NOW() WHERE nature = 'ACEX';

UPDATE sgi_curricular_rules SET active = FALSE, updated_at = NOW() WHERE nature = 'ACEX' OR category_id IN ('AC', 'OUTROS_AC');

UPDATE sgi_activity_categories SET active = FALSE, updated_at = NOW() WHERE nature = 'ACEX' OR category_id IN ('AC', 'OUTROS_AC');

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_01', '1. Eventos científicos da área do curso — grade antiga',
    'AC', 'Conferências, simpósios, congressos, seminários e fóruns da área específica. Regra: Palestrante/apresentador: até 16h/semestre; Ouvinte: até 4h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_activity_subcategories (
    course_id, category_id, subcategory_id, name, description,
    active, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_01',
    'PALESTRANTE_APRESENTADOR', 'Palestrante/apresentador',
    'Palestrante/apresentador', TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id, subcategory_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_subcategories (
    course_id, category_id, subcategory_id, name, description,
    active, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_01',
    'OUVINTE', 'Ouvinte',
    'Ouvinte', TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id, subcategory_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_01-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_01', 'PALESTRANTE_APRESENTADOR',
    NULL,
    2022,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_01-2',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_01', 'OUVINTE',
    NULL,
    2022,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_02', '2. Eventos científicos de outras áreas — grade antiga',
    'AC', 'Conferências, simpósios, congressos, seminários e fóruns de outras áreas. Regra: até 4h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_02-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_02', NULL,
    NULL,
    2022,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_03', '3. Cursos e programas da área do curso — grade antiga',
    'AC', 'Atualização, aperfeiçoamento, programas e cursos de extensão universitária da área específica. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_03-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_03', NULL,
    NULL,
    2022,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_04', '4. Cursos e programas de outras áreas — grade antiga',
    'AC', 'Atualização, aperfeiçoamento, programas e cursos de extensão universitária de outras áreas. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_04-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_04', NULL,
    NULL,
    2022,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_05', '5. Apresentações públicas de trabalhos científicos — grade antiga',
    'AC', 'Presença em defesas e apresentações públicas de trabalhos científicos da área. Regra: 1h por defesa; até 5h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_05-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_05', NULL,
    NULL,
    2022,
    'EQUIVALENCE', 1, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_05-2',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_05', NULL,
    NULL,
    2022,
    'SEMESTER', 5, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_06', '6. Monitoria em disciplina do curso — grade antiga',
    'AC', 'Exercício de monitoria em disciplinas do curso. Regra: até 16h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_06-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_06', NULL,
    NULL,
    2022,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_07', '7. Projetos de iniciação ou extensão — grade antiga',
    'AC', 'Iniciação científica, tecnológica, de inovação ou extensão, sem aproveitamento como estágio curricular. Regra: até 16h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_07-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_07', NULL,
    NULL,
    2022,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_08', '8. Cursos livres de idiomas e informática — grade antiga',
    'AC', 'Cursos livres de idiomas e informática. Regra: até 4h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_08-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_08', NULL,
    NULL,
    2022,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_09', '9. Atividades voluntárias da área — grade antiga',
    'AC', 'Atividade voluntária da área, inclusive entidades acadêmicas e organização de eventos. Regra: até 16h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_09-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_09', NULL,
    NULL,
    2022,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_10', '10. Estágio não aproveitado como disciplina — grade antiga',
    'AC', 'Estágio que não tenha sido aproveitado como disciplina. Regra: até 4h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_10-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_10', NULL,
    NULL,
    2022,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_11', '11. Publicação científica — grade antiga',
    'AC', 'Publicação em periódico, livro ou capítulo, como autor ou coautor. Regra: 16h por publicação.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_11-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_11', NULL,
    NULL,
    2022,
    'EQUIVALENCE', 16, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_12', '12. Premiação ou participação em competição acadêmica — grade antiga',
    'AC', 'Premiação de trabalho acadêmico ou competição na área do curso. Regra: 16h por premiação/participação.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_12-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_12', NULL,
    NULL,
    2022,
    'EQUIVALENCE', 16, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_13', '13. Representação da UFF — grade antiga',
    'AC', 'Representação da UFF em atividades culturais, desportivas ou tecnológicas. Regra: Cultural/desportiva: até 4h/semestre; Tecnológica: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_activity_subcategories (
    course_id, category_id, subcategory_id, name, description,
    active, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_13',
    'CULTURAL_DESPORTIVA', 'Cultural/desportiva',
    'Cultural/desportiva', TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id, subcategory_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_subcategories (
    course_id, category_id, subcategory_id, name, description,
    active, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_13',
    'TECNOLÓGICA', 'Tecnológica',
    'Tecnológica', TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id, subcategory_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_13-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_13', 'CULTURAL_DESPORTIVA',
    NULL,
    2022,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_13-2',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_13', 'TECNOLÓGICA',
    NULL,
    2022,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_14', '14. Certificações da área do curso — grade antiga',
    'AC', 'Certificações na área específica do curso. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_14-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_14', NULL,
    NULL,
    2022,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_15', '15. Conselho de professores e alunos — grade antiga',
    'AC', 'Participação no conselho de professores e alunos. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_15-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_15', NULL,
    NULL,
    2022,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_16', '16. Grupo de estudos supervisionado — grade antiga',
    'AC', 'Grupo de estudos da área supervisionado por professor. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();


INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_16-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_16', NULL,
    NULL,
    2022,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_17', '17. Disciplina eletiva — grade antiga',
    'AC', 'Disciplina de outro curso/departamento não computada como optativa. Regra: 4h por disciplina.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_17-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-v0', 'AC',
    'AC_ANTIGA_17', NULL,
    NULL,
    2022,
    'EQUIVALENCE', 4, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_01', '1. Eventos científicos da área do curso — ouvinte — grade nova',
    'AC', 'Participação como ouvinte em eventos científicos da área específica. Regra: até 4h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_01-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_01', NULL,
    2023,
    NULL,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_02', '2. Eventos científicos de outras áreas — grade nova',
    'AC', 'Participação em eventos científicos de outras áreas. Regra: até 4h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_02-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_02', NULL,
    2023,
    NULL,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_03', '3. Cursos da área do curso — grade nova',
    'AC', 'Cursos de atualização e aperfeiçoamento da área específica. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_03-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_03', NULL,
    2023,
    NULL,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_04', '4. Cursos de outras áreas — grade nova',
    'AC', 'Cursos de atualização e aperfeiçoamento de outras áreas. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_04-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_04', NULL,
    2023,
    NULL,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_05', '5. Apresentações públicas de trabalhos científicos — grade nova',
    'AC', 'Presença em defesas e apresentações públicas de trabalhos científicos da área. Regra: 1h por defesa; até 5h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_05-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_05', NULL,
    2023,
    NULL,
    'EQUIVALENCE', 1, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_05-2',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_05', NULL,
    2023,
    NULL,
    'SEMESTER', 5, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_06', '6. Monitoria em disciplina do curso — grade nova',
    'AC', 'Exercício de monitoria em disciplinas do curso. Regra: até 16h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_06-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_06', NULL,
    2023,
    NULL,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_07', '7. Projetos de iniciação — grade nova',
    'AC', 'Iniciação científica, tecnológica ou de inovação, sem aproveitamento como estágio curricular. Regra: até 16h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_07-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_07', NULL,
    2023,
    NULL,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_08', '8. Cursos livres de idiomas e informática — grade nova',
    'AC', 'Cursos livres de idiomas e informática. Regra: até 4h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_08-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_08', NULL,
    2023,
    NULL,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_09', '9. Atividades voluntárias internas à UFF — grade nova',
    'AC', 'Atividade voluntária interna à UFF relacionada à área específica. Regra: até 16h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_09-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_09', NULL,
    2023,
    NULL,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_10', '10. Estágio não obrigatório — grade nova',
    'AC', 'Realização de estágio não obrigatório. Regra: até 16h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_10-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_10', NULL,
    2023,
    NULL,
    'SEMESTER', 16, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_11', '11. Publicação científica — grade nova',
    'AC', 'Publicação em periódico, livro ou capítulo, como autor ou coautor. Regra: 16h por publicação.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_11-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_11', NULL,
    2023,
    NULL,
    'EQUIVALENCE', 16, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_12', '12. Premiação ou participação em competição acadêmica — grade nova',
    'AC', 'Premiação de trabalho acadêmico ou competição na área do curso. Regra: 16h por premiação/participação.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_12-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_12', NULL,
    2023,
    NULL,
    'EQUIVALENCE', 16, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_13', '13. Representação da UFF — grade nova',
    'AC', 'Representação da UFF em atividades desportivas ou tecnológicas. Regra: Desportiva: até 4h/semestre; Tecnológica: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_activity_subcategories (
    course_id, category_id, subcategory_id, name, description,
    active, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_13',
    'DESPORTIVA', 'Desportiva',
    'Desportiva', TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id, subcategory_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_subcategories (
    course_id, category_id, subcategory_id, name, description,
    active, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_13',
    'TECNOLÓGICA', 'Tecnológica',
    'Tecnológica', TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id, subcategory_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_13-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_13', 'DESPORTIVA',
    2023,
    NULL,
    'SEMESTER', 4, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_13-2',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_13', 'TECNOLÓGICA',
    2023,
    NULL,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_14', '14. Certificações da área do curso — grade nova',
    'AC', 'Certificações na área específica do curso. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_14-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_14', NULL,
    2023,
    NULL,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_15', '15. Conselho de professores e alunos — grade nova',
    'AC', 'Participação no conselho de professores e alunos. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_15-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_15', NULL,
    2023,
    NULL,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_16', '16. Grupo de estudos supervisionado — grade nova',
    'AC', 'Grupo de estudos da área supervisionado por professor. Regra: até 8h/semestre.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_16-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_16', NULL,
    2023,
    NULL,
    'SEMESTER', 8, 'HOURS',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_17', '17. Disciplina eletiva — grade nova',
    'AC', 'Disciplina de outro curso/departamento não computada como optativa. Regra: 4h por disciplina.', TRUE, FALSE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    active = TRUE,
    requires_manual_review = FALSE,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_17-1',
    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', 'AC',
    'AC_NOVA_17', NULL,
    2023,
    NULL,
    'EQUIVALENCE', 4, 'UNIT',
    TRUE, FALSE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    subtype = EXCLUDED.subtype,
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    limit_type = EXCLUDED.limit_type,
    limit_hours = EXCLUDED.limit_hours,
    limit_unit = EXCLUDED.limit_unit,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_ANTIGA_NAO_PREVISTA',
    'Atividade de AC não prevista — grade antiga', 'AC',
    'Sujeita à análise manual; não há cálculo automático de carga potencial.',
    TRUE, TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    active = TRUE,
    requires_manual_review = TRUE,
    description = EXCLUDED.description,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_antiga_nao_prevista', 'curso-ciencia-computacao',
    'grade-ciencia-computacao-v0', 'AC', 'AC_ANTIGA_NAO_PREVISTA', NULL,
    NULL,
    2022,
    'EQUIVALENCE', 0, 'UNIT', TRUE, TRUE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    active = TRUE,
    updated_at = NOW();

INSERT INTO sgi_activity_categories (
    course_id, category_id, name, nature, description, active,
    requires_manual_review, created_at, updated_at
) VALUES (
    'curso-ciencia-computacao', 'AC_NOVA_NAO_PREVISTA',
    'Atividade de AC não prevista — grade nova', 'AC',
    'Sujeita à análise manual; não há cálculo automático de carga potencial.',
    TRUE, TRUE, NOW(), NOW()
)
ON CONFLICT (course_id, category_id) DO UPDATE SET
    active = TRUE,
    requires_manual_review = TRUE,
    description = EXCLUDED.description,
    updated_at = NOW();

INSERT INTO sgi_curricular_rules (
    rule_id, course_id, grade_id, nature, category_id, subtype,
    admission_year_start, admission_year_end, limit_type,
    limit_hours, limit_unit, requires_formal_proof,
    allows_unlisted, active, created_at, updated_at
) VALUES (
    'rule-ac_nova_nao_prevista', 'curso-ciencia-computacao',
    'grade-ciencia-computacao-2023', 'AC', 'AC_NOVA_NAO_PREVISTA', NULL,
    2023,
    NULL,
    'EQUIVALENCE', 0, 'UNIT', TRUE, TRUE, TRUE, NOW(), NOW()
)
ON CONFLICT (rule_id) DO UPDATE SET
    admission_year_start = EXCLUDED.admission_year_start,
    admission_year_end = EXCLUDED.admission_year_end,
    active = TRUE,
    updated_at = NOW();

