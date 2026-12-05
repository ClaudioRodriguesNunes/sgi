-- VFI-D4-COR-05: lifecycle and auditable transitions for grade succession.
-- Existing rows are intentionally preserved as LEGACY_UNCLASSIFIED. They are
-- not promoted to APPROVED and therefore cannot create new academic effects
-- until a human decision classifies them through an authorized flow.

ALTER TABLE sgi_curriculum_grade_successions
    ADD COLUMN state TEXT NOT NULL DEFAULT 'LEGACY_UNCLASSIFIED',
    ADD COLUMN state_version BIGINT NOT NULL DEFAULT 1,
    ADD COLUMN submitted_by TEXT REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    ADD COLUMN submitted_at TIMESTAMPTZ,
    ADD COLUMN approved_by TEXT REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    ADD COLUMN approved_at TIMESTAMPTZ,
    ADD COLUMN inactivated_by TEXT REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    ADD COLUMN inactivated_at TIMESTAMPTZ,
    ADD COLUMN removed_by TEXT REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    ADD COLUMN removed_at TIMESTAMPTZ;

ALTER TABLE sgi_curriculum_grade_successions
    ADD CONSTRAINT sgi_curriculum_grade_successions_state_check
        CHECK (state IN ('PREPARATION', 'SUBMITTED', 'APPROVED', 'INACTIVE', 'REMOVED', 'LEGACY_UNCLASSIFIED'));
ALTER TABLE sgi_curriculum_grade_successions
    ADD CONSTRAINT sgi_curriculum_grade_successions_state_version_check
        CHECK (state_version >= 1);
ALTER TABLE sgi_curriculum_grade_successions
    ADD CONSTRAINT sgi_curriculum_grade_successions_approved_fields_check
        CHECK (
            state <> 'APPROVED'
            OR (active = TRUE AND approved_by IS NOT NULL AND approved_at IS NOT NULL)
        );
ALTER TABLE sgi_curriculum_grade_successions
    ADD CONSTRAINT sgi_curriculum_grade_successions_approved_active_check
        CHECK (state <> 'APPROVED' OR active = TRUE);

CREATE TABLE sgi_curriculum_grade_succession_events (
    event_id TEXT PRIMARY KEY,
    succession_id TEXT NOT NULL REFERENCES sgi_curriculum_grade_successions(succession_id) ON DELETE RESTRICT,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    source_grade_id TEXT NOT NULL,
    target_grade_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    previous_state TEXT,
    new_state TEXT NOT NULL,
    snapshot JSONB NOT NULL,
    actor_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    state_version BIGINT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_curriculum_grade_succession_events_type_check
        CHECK (event_type IN ('CREATED', 'CONFIGURED', 'SUBMITTED', 'APPROVED', 'REMOVED', 'INACTIVATED')),
    CONSTRAINT sgi_curriculum_grade_succession_events_snapshot_check
        CHECK (jsonb_typeof(snapshot) = 'object'),
    CONSTRAINT sgi_curriculum_grade_succession_events_version_check
        CHECK (state_version >= 1)
);
CREATE INDEX sgi_curriculum_grade_succession_events_lookup_idx
    ON sgi_curriculum_grade_succession_events (succession_id, occurred_at, state_version);

CREATE OR REPLACE FUNCTION sgi_protect_grade_succession_event_history()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'grade succession event history is immutable';
END;
$$;
CREATE TRIGGER sgi_curriculum_grade_succession_events_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_curriculum_grade_succession_events
FOR EACH ROW EXECUTE FUNCTION sgi_protect_grade_succession_event_history();
