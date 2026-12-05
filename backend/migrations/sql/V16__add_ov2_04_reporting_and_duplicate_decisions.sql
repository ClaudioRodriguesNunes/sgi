-- OV2-04: durable evidence snapshots and human duplicate assessments.

CREATE TABLE sgi_certificate_duplicate_evidence_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    certificate_id TEXT NOT NULL REFERENCES sgi_submitted_certificates(certificate_id),
    revision_id TEXT NOT NULL REFERENCES sgi_certificate_revisions(revision_id),
    candidate_certificate_id TEXT NOT NULL REFERENCES sgi_submitted_certificates(certificate_id),
    candidate_revision_id TEXT NOT NULL REFERENCES sgi_certificate_revisions(revision_id),
    sanitized_snapshot JSONB NOT NULL,
    digest_sha256 TEXT NOT NULL CHECK (digest_sha256 ~ '^[0-9a-f]{64}$'),
    correlation_id TEXT NOT NULL,
    actor_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    created_at TIMESTAMPTZ NOT NULL,
    UNIQUE (snapshot_id, certificate_id, revision_id),
    UNIQUE (snapshot_id, candidate_certificate_id, candidate_revision_id)
);

CREATE TABLE sgi_certificate_duplicate_assessments (
    assessment_id TEXT PRIMARY KEY,
    certificate_id TEXT NOT NULL REFERENCES sgi_submitted_certificates(certificate_id),
    revision_id TEXT NOT NULL REFERENCES sgi_certificate_revisions(revision_id),
    candidate_certificate_id TEXT NOT NULL REFERENCES sgi_submitted_certificates(certificate_id),
    candidate_revision_id TEXT NOT NULL REFERENCES sgi_certificate_revisions(revision_id),
    original_certificate_id TEXT REFERENCES sgi_submitted_certificates(certificate_id),
    original_revision_id TEXT REFERENCES sgi_certificate_revisions(revision_id),
    outcome TEXT NOT NULL CHECK (outcome IN ('CONFIRMADA', 'AFASTADA')),
    justification TEXT NOT NULL CHECK (char_length(btrim(justification)) BETWEEN 1 AND 2000),
    author_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id),
    snapshot_id TEXT NOT NULL REFERENCES sgi_certificate_duplicate_evidence_snapshots(snapshot_id),
    evidence_digest_sha256 TEXT NOT NULL CHECK (evidence_digest_sha256 ~ '^[0-9a-f]{64}$'),
    idempotency_key TEXT NOT NULL,
    payload_fingerprint TEXT NOT NULL CHECK (payload_fingerprint ~ '^[0-9a-f]{64}$'),
    decided_at TIMESTAMPTZ NOT NULL,
    docente_status TEXT NOT NULL,
    institutional_status TEXT NOT NULL,
    homologated_hours INTEGER NOT NULL CHECK (homologated_hours >= 0),
    UNIQUE (certificate_id, revision_id),
    UNIQUE (author_user_id, idempotency_key),
    CONSTRAINT sgi_duplicate_assessment_original_check CHECK (
        (outcome = 'CONFIRMADA' AND original_certificate_id = candidate_certificate_id AND original_revision_id = candidate_revision_id)
        OR (outcome = 'AFASTADA' AND original_certificate_id IS NULL AND original_revision_id IS NULL)
    ),
    CONSTRAINT sgi_duplicate_assessment_candidate_check CHECK (
        certificate_id <> candidate_certificate_id
    )
);

CREATE INDEX sgi_duplicate_evidence_lookup_idx
    ON sgi_certificate_duplicate_evidence_snapshots (certificate_id, revision_id, created_at DESC);
CREATE INDEX sgi_duplicate_assessment_history_idx
    ON sgi_certificate_duplicate_assessments (certificate_id, decided_at DESC, assessment_id DESC);
CREATE INDEX sgi_duplicate_assessment_course_idx
    ON sgi_certificate_duplicate_assessments (course_id, outcome, decided_at DESC);

CREATE INDEX IF NOT EXISTS sgi_submitted_certificates_user_order_idx
    ON sgi_submitted_certificates (user_id, submitted_at DESC, certificate_id DESC);
CREATE INDEX IF NOT EXISTS sgi_submitted_certificates_course_docente_order_idx
    ON sgi_submitted_certificates (course_id, docente_status, submitted_at DESC, certificate_id DESC);
CREATE INDEX IF NOT EXISTS sgi_submitted_certificates_course_institutional_order_idx
    ON sgi_submitted_certificates (course_id, institutional_status, submitted_at DESC, certificate_id DESC);
CREATE INDEX IF NOT EXISTS sgi_submitted_certificates_course_decided_order_idx
    ON sgi_submitted_certificates (course_id, docente_status, decided_at DESC, certificate_id DESC);
