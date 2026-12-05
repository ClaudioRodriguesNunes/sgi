-- G11.5-R1: protect append-only complement evidence relationships.
-- V28 is kept immutable; this forward migration closes the proven gap.

CREATE OR REPLACE FUNCTION sgi_protect_academic_submission_evidence_links()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE'
       OR OLD.complement_request_id IS DISTINCT FROM NEW.complement_request_id
       OR OLD.replaces_evidence_id IS DISTINCT FROM NEW.replaces_evidence_id THEN
        RAISE EXCEPTION 'academic submission evidence links are immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER sgi_academic_submission_evidence_links_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_submission_evidence
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_submission_evidence_links();
