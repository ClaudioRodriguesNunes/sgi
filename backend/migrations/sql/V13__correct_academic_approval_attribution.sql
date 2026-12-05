-- OV1-10 correction: copied configurations are not academically approved until
-- an authorized validator completes the approval transition.

ALTER TABLE sgi_academic_rule_versions
    ALTER COLUMN approved_by DROP NOT NULL,
    ALTER COLUMN approved_at DROP NOT NULL;

-- Historical rows are intentionally not rewritten. PostgreSQL still enforces
-- this constraint for every row inserted or updated after this migration.
ALTER TABLE sgi_academic_rule_versions
    ADD CONSTRAINT sgi_academic_rule_versions_approval_attribution_check CHECK (
        (status IN ('PENDING_REVIEW', 'CHANGES_REQUESTED')
            AND approved_by IS NULL AND approved_at IS NULL)
        OR (status IN ('PENDING_ACTIVATION', 'ACTIVE', 'SUPERSEDED', 'INACTIVE')
            AND approved_by IS NOT NULL AND approved_at IS NOT NULL)
    ) NOT VALID;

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
    IF OLD.status = 'PENDING_REVIEW' AND NEW.status = 'PENDING_ACTIVATION' THEN
        IF NEW.approved_by IS NULL OR NEW.approved_at IS NULL THEN
            RAISE EXCEPTION 'academic approval attribution is incomplete';
        END IF;
    ELSIF OLD.status = 'PENDING_REVIEW' AND NEW.status = 'CHANGES_REQUESTED' THEN
        IF NEW.approved_by IS NOT NULL OR NEW.approved_at IS NOT NULL THEN
            RAISE EXCEPTION 'changes requested cannot be recorded as academic approval';
        END IF;
    ELSIF OLD.approved_by IS DISTINCT FROM NEW.approved_by
       OR OLD.approved_at IS DISTINCT FROM NEW.approved_at THEN
        RAISE EXCEPTION 'academic approval attribution is immutable';
    END IF;
    IF NEW.state_version <> OLD.state_version + 1 THEN
        RAISE EXCEPTION 'academic rule version state transition must increment state_version';
    END IF;
    RETURN NEW;
END;
$$;
