-- CAT-PED-02: one SGI course per institutional IDCURSO, with source traceability.
CREATE TABLE sgi_institutional_catalog_import_runs (
    import_run_id TEXT PRIMARY KEY,
    source_sha256 TEXT NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    manifest_sha256 TEXT NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    authorization_reference TEXT NOT NULL CHECK (length(trim(authorization_reference)) BETWEEN 1 AND 160),
    executed_at TIMESTAMPTZ NOT NULL, created_count INTEGER NOT NULL CHECK (created_count >= 0), associated_count INTEGER NOT NULL CHECK (associated_count >= 0)
);
CREATE TABLE sgi_institutional_course_identities (
    institutional_id TEXT PRIMARY KEY, course_id TEXT NOT NULL UNIQUE REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    source_sha256 TEXT NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'), source_offers JSONB NOT NULL CHECK (jsonb_typeof(source_offers) = 'array'),
    approval_basis TEXT NOT NULL CHECK (approval_basis = 'CSV_INSTITUTIONAL_PREAPPROVAL'), import_run_id TEXT NOT NULL REFERENCES sgi_institutional_catalog_import_runs(import_run_id) ON DELETE RESTRICT, recorded_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX sgi_institutional_course_identities_import_run_idx ON sgi_institutional_course_identities (import_run_id, institutional_id);
