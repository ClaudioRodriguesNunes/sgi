-- G11.7: scope evidence deletion without weakening historical immutability.
-- V29 remains unchanged; this forward migration replaces its trigger function
-- and trigger with the narrower, evidence-history-aware contract.

CREATE OR REPLACE FUNCTION sgi_protect_academic_submission_evidence_links()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.complement_request_id IS DISTINCT FROM NEW.complement_request_id
           OR OLD.replaces_evidence_id IS DISTINCT FROM NEW.replaces_evidence_id THEN
            RAISE EXCEPTION 'academic submission evidence links are immutable';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.complement_request_id IS NOT NULL
           OR OLD.replaces_evidence_id IS NOT NULL
           OR EXISTS (
               SELECT 1
               FROM sgi_academic_submission_evidence replacement
               WHERE replacement.replaces_evidence_id = OLD.evidence_id
           )
           OR EXISTS (
               SELECT 1
               FROM sgi_academic_submission_complement_responses response
               WHERE response.response_evidence_id = OLD.evidence_id
           )
           OR EXISTS (
               SELECT 1
               FROM sgi_academic_submission_complement_requests request
               WHERE request.submission_id = OLD.submission_id
           )
           OR EXISTS (
               SELECT 1
               FROM sgi_academic_submissions submission
               WHERE submission.submission_id = OLD.submission_id
                 AND submission.status <> 'DRAFT'
           )
           OR EXISTS (
               SELECT 1
               FROM sgi_academic_submission_decision_snapshots snapshot
               WHERE snapshot.submission_id = OLD.submission_id
           ) THEN
            RAISE EXCEPTION 'academic submission evidence is historically protected';
        END IF;
        RETURN OLD;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS sgi_academic_submission_evidence_links_immutable_trigger
    ON sgi_academic_submission_evidence;

CREATE TRIGGER sgi_academic_submission_evidence_links_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_academic_submission_evidence
FOR EACH ROW EXECUTE FUNCTION sgi_protect_academic_submission_evidence_links();
