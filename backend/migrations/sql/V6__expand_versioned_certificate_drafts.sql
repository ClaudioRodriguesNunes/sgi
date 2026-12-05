-- OV1-04: expansão somente; registros legados permanecem sem versão.
ALTER TABLE sgi_certificate_metadata_drafts ADD COLUMN IF NOT EXISTS version BIGINT;
ALTER TABLE sgi_certificate_metadata_drafts ADD COLUMN IF NOT EXISTS lifecycle_status TEXT;
ALTER TABLE sgi_certificate_metadata_drafts ADD COLUMN IF NOT EXISTS withdrawn_at TIMESTAMPTZ;

ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS withdrawn_at TIMESTAMPTZ;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_activity_title TEXT;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_category_id TEXT;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_category_nature TEXT;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_subtype TEXT;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_declared_hours INTEGER;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_realization_month INTEGER;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_realization_year INTEGER;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_reference_semester TEXT;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_responsible_institution TEXT;
ALTER TABLE sgi_submitted_certificates ADD COLUMN IF NOT EXISTS snapshot_proof_type TEXT;

ALTER TABLE sgi_certificate_metadata_drafts
    ADD CONSTRAINT sgi_certificate_metadata_drafts_version_check
    CHECK (version IS NULL OR version >= 1) NOT VALID;
ALTER TABLE sgi_certificate_metadata_drafts
    ADD CONSTRAINT sgi_certificate_metadata_drafts_lifecycle_check
    CHECK (lifecycle_status IS NULL OR lifecycle_status IN ('DRAFT', 'SUBMITTED', 'CORRECTION', 'WITHDRAWN')) NOT VALID;

