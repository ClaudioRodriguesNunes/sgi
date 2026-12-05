-- OV2-01: immutable certificate revisions, ternary project/scholarship facts,
-- official internal notification contract and revision-aware academic history.

ALTER TABLE sgi_certificate_metadata_drafts
    ADD COLUMN IF NOT EXISTS project_condition TEXT;
ALTER TABLE sgi_certificate_metadata_drafts
    ADD COLUMN IF NOT EXISTS project_name TEXT;
ALTER TABLE sgi_certificate_metadata_drafts
    ADD COLUMN IF NOT EXISTS scholarship_condition TEXT;

UPDATE sgi_certificate_metadata_drafts
SET project_condition = 'DESCONHECIDO'
WHERE project_condition IS NULL;

UPDATE sgi_certificate_metadata_drafts
SET scholarship_condition = 'DESCONHECIDO'
WHERE scholarship_condition IS NULL;

ALTER TABLE sgi_certificate_metadata_drafts
    ADD CONSTRAINT sgi_certificate_metadata_drafts_project_condition_check
    CHECK (project_condition IS NULL OR project_condition IN (
        'COM_PROJETO', 'SEM_PROJETO', 'DESCONHECIDO'
    ));
ALTER TABLE sgi_certificate_metadata_drafts
    ADD CONSTRAINT sgi_certificate_metadata_drafts_project_consistency_check
    CHECK (
        project_condition IS NULL
        OR project_condition = 'DESCONHECIDO'
        OR (project_condition = 'COM_PROJETO' AND project_name IS NOT NULL AND BTRIM(project_name) <> '')
        OR (project_condition = 'SEM_PROJETO' AND project_name IS NULL)
    );
ALTER TABLE sgi_certificate_metadata_drafts
    ADD CONSTRAINT sgi_certificate_metadata_drafts_scholarship_condition_check
    CHECK (scholarship_condition IS NULL OR scholarship_condition IN (
        'COM_BOLSA', 'SEM_BOLSA', 'DESCONHECIDO'
    ));

CREATE TABLE sgi_certificate_revisions (
    revision_id TEXT PRIMARY KEY,
    certificate_id TEXT NOT NULL,
    revision_number INTEGER NOT NULL,
    metadata_id TEXT NOT NULL REFERENCES sgi_certificate_metadata_drafts(metadata_id),
    file_id TEXT NOT NULL REFERENCES sgi_certificate_file_references(file_id),
    author_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    profile_id TEXT NOT NULL REFERENCES sgi_academic_profiles(profile_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    grade_id TEXT NOT NULL REFERENCES sgi_curriculum_grades(grade_id),
    activity_title TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_nature TEXT NOT NULL,
    subtype TEXT,
    declared_hours INTEGER NOT NULL,
    realization_month INTEGER NOT NULL,
    realization_year INTEGER NOT NULL,
    reference_semester TEXT NOT NULL,
    responsible_institution TEXT NOT NULL,
    proof_type TEXT NOT NULL,
    project_condition TEXT NOT NULL,
    project_name TEXT,
    scholarship_condition TEXT NOT NULL,
    unit_count INTEGER,
    potential_hours INTEGER,
    potential_rule TEXT NOT NULL DEFAULT '',
    original_filename TEXT NOT NULL,
    storage_reference TEXT NOT NULL,
    content_hash_algorithm TEXT,
    content_hash TEXT,
    file_extension TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    file_mime_type TEXT NOT NULL,
    file_uploaded_at TIMESTAMPTZ NOT NULL,
    academic_rule_version_id TEXT NOT NULL REFERENCES sgi_academic_rule_versions(rule_version_id),
    academic_rule_checksum TEXT NOT NULL,
    academic_calculation_snapshot JSONB NOT NULL,
    document_date DATE,
    deadline_policy_id TEXT,
    deadline_policy_version INTEGER,
    deadline_months INTEGER,
    deadline_date DATE,
    submitted_outside_deadline BOOLEAN,
    late_submission_justification TEXT,
    submitted_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_certificate_revisions_number_unique
        UNIQUE (certificate_id, revision_number),
    CONSTRAINT sgi_certificate_revisions_case_id_unique
        UNIQUE (certificate_id, revision_id),
    CONSTRAINT sgi_certificate_revisions_certificate_fk
        FOREIGN KEY (certificate_id)
        REFERENCES sgi_submitted_certificates(certificate_id)
        DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT sgi_certificate_revisions_revision_number_check
        CHECK (revision_number >= 1),
    CONSTRAINT sgi_certificate_revisions_category_check
        CHECK (category_nature IN ('AC', 'ACEX')),
    CONSTRAINT sgi_certificate_revisions_project_condition_check
        CHECK (project_condition IN ('COM_PROJETO', 'SEM_PROJETO', 'DESCONHECIDO')),
    CONSTRAINT sgi_certificate_revisions_project_consistency_check
        CHECK (
            (project_condition = 'COM_PROJETO' AND project_name IS NOT NULL AND BTRIM(project_name) <> '')
            OR (project_condition IN ('SEM_PROJETO', 'DESCONHECIDO') AND project_name IS NULL)
        ),
    CONSTRAINT sgi_certificate_revisions_scholarship_condition_check
        CHECK (scholarship_condition IN ('COM_BOLSA', 'SEM_BOLSA', 'DESCONHECIDO')),
    CONSTRAINT sgi_certificate_revisions_hours_check
        CHECK (declared_hours BETWEEN 1 AND 1000),
    CONSTRAINT sgi_certificate_revisions_file_size_check
        CHECK (file_size_bytes > 0)
);

CREATE INDEX sgi_certificate_revisions_case_order_idx
ON sgi_certificate_revisions (certificate_id, revision_number DESC);

CREATE FUNCTION sgi_protect_certificate_revision()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'certificate revision is immutable';
END;
$$;

CREATE TRIGGER sgi_certificate_revisions_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_certificate_revisions
FOR EACH ROW EXECUTE FUNCTION sgi_protect_certificate_revision();

ALTER TABLE sgi_submitted_certificates
    ADD COLUMN IF NOT EXISTS current_revision_id TEXT;
ALTER TABLE sgi_submitted_certificates
    ADD COLUMN IF NOT EXISTS current_revision_number INTEGER;
ALTER TABLE sgi_submitted_certificates
    ADD COLUMN IF NOT EXISTS snapshot_project_condition TEXT;
ALTER TABLE sgi_submitted_certificates
    ADD COLUMN IF NOT EXISTS snapshot_project_name TEXT;
ALTER TABLE sgi_submitted_certificates
    ADD COLUMN IF NOT EXISTS snapshot_scholarship_condition TEXT;

INSERT INTO sgi_certificate_revisions (
    revision_id, certificate_id, revision_number, metadata_id, file_id,
    author_user_id, user_id, profile_id, course_id, grade_id,
    activity_title, category_id, category_nature, subtype, declared_hours,
    realization_month, realization_year, reference_semester,
    responsible_institution, proof_type, project_condition, project_name,
    scholarship_condition, unit_count, potential_hours, potential_rule,
    original_filename, storage_reference, content_hash_algorithm, content_hash,
    file_extension, file_size_bytes, file_mime_type, file_uploaded_at,
    academic_rule_version_id, academic_rule_checksum,
    academic_calculation_snapshot, document_date, deadline_policy_id,
    deadline_policy_version, deadline_months, deadline_date,
    submitted_outside_deadline, late_submission_justification, submitted_at
)
SELECT
    submitted.certificate_id || ':revision:1',
    submitted.certificate_id,
    1,
    submitted.metadata_id,
    submitted.file_id,
    submitted.user_id,
    submitted.user_id,
    submitted.profile_id,
    submitted.course_id,
    submitted.grade_id,
    COALESCE(submitted.snapshot_activity_title, metadata.activity_title),
    COALESCE(submitted.snapshot_category_id, metadata.category_id),
    COALESCE(submitted.snapshot_category_nature, metadata.category_nature),
    COALESCE(submitted.snapshot_subtype, metadata.subtype),
    COALESCE(submitted.snapshot_declared_hours, metadata.declared_hours),
    COALESCE(submitted.snapshot_realization_month, metadata.realization_month),
    COALESCE(submitted.snapshot_realization_year, metadata.realization_year),
    COALESCE(submitted.snapshot_reference_semester, metadata.reference_semester),
    COALESCE(submitted.snapshot_responsible_institution, metadata.responsible_institution),
    COALESCE(submitted.snapshot_proof_type, metadata.proof_type),
    'DESCONHECIDO',
    NULL,
    'DESCONHECIDO',
    metadata.unit_count,
    metadata.potential_hours,
    COALESCE(metadata.potential_rule, ''),
    file_reference.original_filename,
    file_reference.storage_reference,
    file_reference.content_hash_algorithm,
    file_reference.content_hash,
    file_reference.extension,
    file_reference.size_bytes,
    file_reference.mime_type,
    file_reference.uploaded_at,
    submitted.academic_rule_version_id,
    submitted.academic_rule_checksum,
    submitted.academic_calculation_snapshot,
    submitted.document_date,
    submitted.deadline_policy_id,
    submitted.deadline_policy_version,
    submitted.deadline_months,
    submitted.deadline_date,
    submitted.submitted_outside_deadline,
    submitted.late_submission_justification,
    submitted.submitted_at
FROM sgi_submitted_certificates AS submitted
JOIN sgi_certificate_metadata_drafts AS metadata
  ON metadata.metadata_id = submitted.metadata_id
JOIN sgi_certificate_file_references AS file_reference
  ON file_reference.file_id = submitted.file_id;

UPDATE sgi_submitted_certificates
SET current_revision_id = certificate_id || ':revision:1',
    current_revision_number = 1,
    snapshot_project_condition = 'DESCONHECIDO',
    snapshot_project_name = NULL,
    snapshot_scholarship_condition = 'DESCONHECIDO';

ALTER TABLE sgi_submitted_certificates
    ALTER COLUMN current_revision_id SET NOT NULL;
ALTER TABLE sgi_submitted_certificates
    ALTER COLUMN current_revision_number SET NOT NULL;
ALTER TABLE sgi_submitted_certificates
    ALTER COLUMN snapshot_project_condition SET NOT NULL;
ALTER TABLE sgi_submitted_certificates
    ALTER COLUMN snapshot_scholarship_condition SET NOT NULL;
ALTER TABLE sgi_submitted_certificates
    ADD CONSTRAINT sgi_submitted_certificates_current_revision_fk
    FOREIGN KEY (certificate_id, current_revision_id)
    REFERENCES sgi_certificate_revisions(certificate_id, revision_id)
    DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE sgi_submitted_certificates
    ADD CONSTRAINT sgi_submitted_certificates_current_revision_number_check
    CHECK (current_revision_number >= 1);

ALTER TABLE sgi_certificate_status_history
    ADD COLUMN IF NOT EXISTS revision_id TEXT;
UPDATE sgi_certificate_status_history AS history
SET revision_id = submitted.current_revision_id
FROM sgi_submitted_certificates AS submitted
WHERE submitted.certificate_id = history.certificate_id
  AND history.revision_id IS NULL;
ALTER TABLE sgi_certificate_status_history
    ALTER COLUMN revision_id SET NOT NULL;
ALTER TABLE sgi_certificate_status_history
    ADD CONSTRAINT sgi_certificate_status_history_revision_fk
    FOREIGN KEY (certificate_id, revision_id)
    REFERENCES sgi_certificate_revisions(certificate_id, revision_id);

ALTER TABLE sgi_institutional_forwardings
    ADD COLUMN IF NOT EXISTS revision_id TEXT;
UPDATE sgi_institutional_forwardings AS forwarding
SET revision_id = submitted.current_revision_id
FROM sgi_submitted_certificates AS submitted
WHERE submitted.certificate_id = forwarding.certificate_id
  AND forwarding.revision_id IS NULL;
ALTER TABLE sgi_institutional_forwardings
    ALTER COLUMN revision_id SET NOT NULL;
ALTER TABLE sgi_institutional_forwardings
    ADD CONSTRAINT sgi_institutional_forwardings_revision_fk
    FOREIGN KEY (certificate_id, revision_id)
    REFERENCES sgi_certificate_revisions(certificate_id, revision_id);

ALTER TABLE sgi_notification_events
    ADD COLUMN IF NOT EXISTS event_reason TEXT;
ALTER TABLE sgi_notification_events
    ADD COLUMN IF NOT EXISTS academic_state TEXT;
ALTER TABLE sgi_notification_events
    ADD COLUMN IF NOT EXISTS operational_state TEXT;
ALTER TABLE sgi_notification_events
    ADD COLUMN IF NOT EXISTS revision_id TEXT REFERENCES sgi_certificate_revisions(revision_id);
ALTER TABLE sgi_notification_events
    ADD COLUMN IF NOT EXISTS course_id TEXT REFERENCES sgi_courses(course_id);
ALTER TABLE sgi_notification_events DROP CONSTRAINT sgi_notification_events_type_check;
ALTER TABLE sgi_notification_events
    ADD CONSTRAINT sgi_notification_events_type_check CHECK (event_type IN (
        'ACCOUNT_CREATED', 'CERTIFICATE_SUBMITTED', 'DOCENTE_STATUS_CHANGED',
        'INSTITUTIONAL_STATUS_CHANGED', 'CERTIFICATE_REFUSED', 'WORKLOAD_ALERT',
        'SUBMISSAO_RECEBIDA', 'REENVIO_RECEBIDO', 'CORRECAO_SOLICITADA',
        'APROVACAO_DOCENTE_REGISTRADA', 'REPROVACAO_DOCENTE_REGISTRADA',
        'CONFIRMACAO_ACADEMICA_REGISTRADA', 'PENDENCIA_VALIDACAO_CRIADA',
        'INTERVENCAO_OPERACIONAL_REQUERIDA'
    ));

ALTER TABLE sgi_notification_outbox
    ADD COLUMN IF NOT EXISTS event_reason TEXT;
ALTER TABLE sgi_notification_outbox
    ADD COLUMN IF NOT EXISTS academic_state TEXT;
ALTER TABLE sgi_notification_outbox
    ADD COLUMN IF NOT EXISTS operational_state TEXT;
ALTER TABLE sgi_notification_outbox
    ADD COLUMN IF NOT EXISTS revision_id TEXT REFERENCES sgi_certificate_revisions(revision_id);
ALTER TABLE sgi_notification_outbox
    ADD COLUMN IF NOT EXISTS terminal_generation INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sgi_notification_outbox DROP CONSTRAINT sgi_notification_outbox_event_type_check;
ALTER TABLE sgi_notification_outbox
    ADD CONSTRAINT sgi_notification_outbox_event_type_check CHECK (event_type IN (
        'CERTIFICATE_SUBMITTED', 'DOCENTE_STATUS_CHANGED',
        'INSTITUTIONAL_STATUS_CHANGED', 'CERTIFICATE_REFUSED', 'WORKLOAD_ALERT',
        'SUBMISSAO_RECEBIDA', 'REENVIO_RECEBIDO', 'CORRECAO_SOLICITADA',
        'APROVACAO_DOCENTE_REGISTRADA', 'REPROVACAO_DOCENTE_REGISTRADA',
        'CONFIRMACAO_ACADEMICA_REGISTRADA', 'PENDENCIA_VALIDACAO_CRIADA',
        'INTERVENCAO_OPERACIONAL_REQUERIDA'
    ));
ALTER TABLE sgi_notification_outbox
    ADD CONSTRAINT sgi_notification_outbox_terminal_generation_check
    CHECK (terminal_generation >= 0);

ALTER TABLE sgi_task_queue
    ADD COLUMN IF NOT EXISTS failure_generation INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sgi_task_queue
    ADD CONSTRAINT sgi_task_queue_failure_generation_check
    CHECK (failure_generation >= 0);
