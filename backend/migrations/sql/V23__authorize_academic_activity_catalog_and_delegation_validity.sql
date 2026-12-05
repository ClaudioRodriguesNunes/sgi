-- MC-SGI-AC-001 / PO-002.
-- Additive hardening over V22. Legacy readers and historical rows remain intact.

ALTER TABLE sgi_validator_courses
    ADD COLUMN valid_from TIMESTAMPTZ NOT NULL DEFAULT TIMESTAMPTZ '1970-01-01 00:00:00+00',
    ADD COLUMN valid_to TIMESTAMPTZ,
    ADD CONSTRAINT sgi_validator_courses_validity_check
        CHECK (valid_to IS NULL OR valid_from < valid_to);

CREATE INDEX sgi_validator_courses_current_scope_idx
    ON sgi_validator_courses (user_id, course_id, valid_from, valid_to)
    WHERE active;

ALTER TABLE sgi_academic_activities
    ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN approved_by TEXT REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    ADD COLUMN approved_at TIMESTAMPTZ,
    ADD CONSTRAINT sgi_academic_activities_version_check CHECK (version >= 1),
    ADD CONSTRAINT sgi_academic_activities_approval_check CHECK (
        (state = 'ACTIVE' AND approved_by IS NOT NULL AND approved_at IS NOT NULL)
        OR (state <> 'ACTIVE')
    );

CREATE OR REPLACE FUNCTION sgi_protect_academic_activity_version()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'DRAFT' THEN
            RAISE EXCEPTION 'published academic activity versions are immutable';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.status <> 'DRAFT' AND (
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

    IF OLD.status = 'DRAFT' AND NEW.status NOT IN ('DRAFT', 'ACTIVE', 'INACTIVE') THEN
        RAISE EXCEPTION 'invalid academic activity version state transition';
    END IF;
    IF OLD.status = 'ACTIVE' AND NEW.status NOT IN ('ACTIVE', 'SUPERSEDED', 'INACTIVE') THEN
        RAISE EXCEPTION 'invalid academic activity version state transition';
    END IF;
    IF OLD.status IN ('SUPERSEDED', 'INACTIVE') AND NEW.status <> OLD.status THEN
        RAISE EXCEPTION 'historical academic activity version is immutable';
    END IF;
    IF NEW.state_version <> OLD.state_version + 1 THEN
        RAISE EXCEPTION 'academic activity version state transition must increment state_version';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION sgi_protect_academic_activity_content()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    version_status TEXT;
BEGIN
    SELECT status INTO version_status
    FROM sgi_academic_activity_versions
    WHERE activity_version_id = COALESCE(NEW.activity_version_id, OLD.activity_version_id);
    IF version_status IS NULL THEN
        RAISE EXCEPTION 'academic activity version not found';
    END IF;
    IF version_status <> 'DRAFT' THEN
        RAISE EXCEPTION 'published academic activity content is immutable';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$;

DROP TRIGGER IF EXISTS sgi_academic_activity_items_protected_trigger
    ON sgi_academic_activity_items;
CREATE TRIGGER sgi_academic_activity_items_protected_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_activity_items
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_activity_content();

DROP TRIGGER IF EXISTS sgi_academic_activity_rules_protected_trigger
    ON sgi_academic_activity_rules;
CREATE TRIGGER sgi_academic_activity_rules_protected_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_activity_rules
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_activity_content();

DROP TRIGGER IF EXISTS sgi_academic_activity_global_rules_protected_trigger
    ON sgi_academic_activity_global_rules;
CREATE TRIGGER sgi_academic_activity_global_rules_protected_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_activity_global_rules
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_activity_content();

ALTER TABLE sgi_academic_catalog_history
    DROP CONSTRAINT sgi_academic_catalog_history_entity_type_check,
    ADD CONSTRAINT sgi_academic_catalog_history_entity_type_check CHECK (
        entity_type IN (
            'COURSE', 'GRADE', 'CATEGORY', 'SUBCATEGORY', 'RULE',
            'ACTIVITY', 'ACTIVITY_VERSION', 'ACTIVITY_ITEM',
            'ACTIVITY_RULE', 'GLOBAL_RULE', 'TAXONOMY', 'DELEGATION'
        )
    ),
    DROP CONSTRAINT sgi_academic_catalog_history_action_check,
    ADD CONSTRAINT sgi_academic_catalog_history_action_check CHECK (
        action IN (
            'CREATED', 'UPDATED', 'INACTIVATED', 'APPROVED',
            'PUBLISHED', 'SUPERSEDED', 'REVOKED'
        )
    );
