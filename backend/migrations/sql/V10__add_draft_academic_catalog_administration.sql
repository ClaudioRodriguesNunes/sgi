-- Additive academic catalog administration for OV1-08.
-- Legacy ACEX rows and all existing references are intentionally preserved.

ALTER TABLE sgi_courses
    ADD COLUMN administrative_status TEXT,
    ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN created_by TEXT REFERENCES sgi_user_accounts(user_id),
    ADD COLUMN updated_by TEXT REFERENCES sgi_user_accounts(user_id);

UPDATE sgi_courses
SET administrative_status = CASE WHEN active THEN 'ACTIVE' ELSE 'INACTIVE' END;

ALTER TABLE sgi_courses
    ALTER COLUMN administrative_status SET DEFAULT 'DRAFT',
    ALTER COLUMN administrative_status SET NOT NULL,
    ADD CONSTRAINT sgi_courses_administrative_status_check
        CHECK (administrative_status IN ('DRAFT', 'INACTIVE', 'ACTIVE')),
    ADD CONSTRAINT sgi_courses_version_check CHECK (version >= 1);

ALTER TABLE sgi_curriculum_grades
    ADD COLUMN administrative_status TEXT,
    ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN created_by TEXT REFERENCES sgi_user_accounts(user_id),
    ADD COLUMN updated_by TEXT REFERENCES sgi_user_accounts(user_id);

UPDATE sgi_curriculum_grades
SET administrative_status = CASE WHEN active THEN 'ACTIVE' ELSE 'INACTIVE' END;

ALTER TABLE sgi_curriculum_grades
    ALTER COLUMN administrative_status SET DEFAULT 'DRAFT',
    ALTER COLUMN administrative_status SET NOT NULL,
    ADD CONSTRAINT sgi_curriculum_grades_administrative_status_check
        CHECK (administrative_status IN ('DRAFT', 'INACTIVE', 'ACTIVE')),
    ADD CONSTRAINT sgi_curriculum_grades_version_check CHECK (version >= 1);

ALTER TABLE sgi_activity_categories
    ADD COLUMN grade_id TEXT,
    ADD COLUMN administrative_status TEXT,
    ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN created_by TEXT REFERENCES sgi_user_accounts(user_id),
    ADD COLUMN updated_by TEXT REFERENCES sgi_user_accounts(user_id);

UPDATE sgi_activity_categories
SET administrative_status = CASE WHEN active THEN 'ACTIVE' ELSE 'INACTIVE' END;

ALTER TABLE sgi_activity_categories
    ALTER COLUMN administrative_status SET DEFAULT 'DRAFT',
    ALTER COLUMN administrative_status SET NOT NULL,
    ADD CONSTRAINT sgi_activity_categories_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    ADD CONSTRAINT sgi_activity_categories_administrative_status_check
        CHECK (administrative_status IN ('DRAFT', 'INACTIVE', 'ACTIVE')),
    ADD CONSTRAINT sgi_activity_categories_version_check CHECK (version >= 1);

DROP INDEX sgi_activity_categories_course_nature_name_unique_idx;
CREATE UNIQUE INDEX sgi_activity_categories_course_grade_nature_name_unique_idx
ON sgi_activity_categories (
    course_id,
    COALESCE(grade_id, '__LEGACY__'),
    nature,
    LOWER(name)
);

ALTER TABLE sgi_activity_subcategories
    ADD COLUMN grade_id TEXT,
    ADD COLUMN administrative_status TEXT,
    ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN created_by TEXT REFERENCES sgi_user_accounts(user_id),
    ADD COLUMN updated_by TEXT REFERENCES sgi_user_accounts(user_id);

UPDATE sgi_activity_subcategories AS subcategory
SET grade_id = category.grade_id
FROM sgi_activity_categories AS category
WHERE category.course_id = subcategory.course_id
  AND category.category_id = subcategory.category_id;

UPDATE sgi_activity_subcategories
SET administrative_status = CASE WHEN active THEN 'ACTIVE' ELSE 'INACTIVE' END;

ALTER TABLE sgi_activity_subcategories
    ALTER COLUMN administrative_status SET DEFAULT 'DRAFT',
    ALTER COLUMN administrative_status SET NOT NULL,
    ADD CONSTRAINT sgi_activity_subcategories_grade_course_fk
        FOREIGN KEY (grade_id, course_id)
        REFERENCES sgi_curriculum_grades(grade_id, course_id),
    ADD CONSTRAINT sgi_activity_subcategories_administrative_status_check
        CHECK (administrative_status IN ('DRAFT', 'INACTIVE', 'ACTIVE')),
    ADD CONSTRAINT sgi_activity_subcategories_version_check CHECK (version >= 1);

DROP INDEX sgi_activity_subcategories_category_name_unique_idx;
CREATE UNIQUE INDEX sgi_activity_subcategories_grade_category_name_unique_idx
ON sgi_activity_subcategories (
    course_id,
    COALESCE(grade_id, '__LEGACY__'),
    category_id,
    LOWER(name)
);

ALTER TABLE sgi_curricular_rules
    ADD COLUMN effective_from TIMESTAMPTZ,
    ADD COLUMN effective_to TIMESTAMPTZ,
    ADD COLUMN requires_manual_review BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN administrative_status TEXT,
    ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN created_by TEXT REFERENCES sgi_user_accounts(user_id),
    ADD COLUMN updated_by TEXT REFERENCES sgi_user_accounts(user_id);

UPDATE sgi_curricular_rules
SET administrative_status = CASE WHEN active THEN 'ACTIVE' ELSE 'INACTIVE' END;

ALTER TABLE sgi_curricular_rules
    ALTER COLUMN administrative_status SET DEFAULT 'DRAFT',
    ALTER COLUMN administrative_status SET NOT NULL,
    DROP CONSTRAINT sgi_curricular_rules_limit_type_check,
    ADD CONSTRAINT sgi_curricular_rules_limit_type_check
        CHECK (limit_type IN (
            'OCCURRENCE', 'SEMESTER', 'TOTAL_CATEGORY', 'EQUIVALENCE',
            'MANUAL_REVIEW'
        )),
    ADD CONSTRAINT sgi_curricular_rules_effective_range_check
        CHECK (effective_from IS NULL OR effective_to IS NULL OR effective_from <= effective_to),
    ADD CONSTRAINT sgi_curricular_rules_administrative_status_check
        CHECK (administrative_status IN ('DRAFT', 'INACTIVE', 'ACTIVE')),
    ADD CONSTRAINT sgi_curricular_rules_version_check CHECK (version >= 1),
    ADD CONSTRAINT sgi_curricular_rules_manual_review_check
        CHECK (
            (limit_type = 'MANUAL_REVIEW' AND requires_manual_review AND limit_hours = 0)
            OR limit_type <> 'MANUAL_REVIEW'
        );

CREATE TABLE sgi_academic_catalog_history (
    history_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    course_id TEXT,
    grade_id TEXT,
    action TEXT NOT NULL,
    version BIGINT NOT NULL,
    actor_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    occurred_at TIMESTAMPTZ NOT NULL,
    before_state JSONB,
    after_state JSONB,
    CONSTRAINT sgi_academic_catalog_history_entity_type_check
        CHECK (entity_type IN ('COURSE', 'GRADE', 'CATEGORY', 'SUBCATEGORY', 'RULE')),
    CONSTRAINT sgi_academic_catalog_history_action_check
        CHECK (action IN ('CREATED', 'UPDATED', 'INACTIVATED')),
    CONSTRAINT sgi_academic_catalog_history_version_check CHECK (version >= 1)
);

CREATE INDEX sgi_academic_catalog_history_entity_idx
ON sgi_academic_catalog_history (entity_type, entity_id, occurred_at, history_id);

CREATE INDEX sgi_academic_catalog_history_course_grade_idx
ON sgi_academic_catalog_history (course_id, grade_id, occurred_at);
