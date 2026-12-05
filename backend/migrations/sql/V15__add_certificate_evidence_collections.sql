-- OV2-02: editable evidence collections and immutable per-revision snapshots.

ALTER TABLE sgi_certificate_file_references
    DROP CONSTRAINT sgi_certificate_file_references_metadata_unique;

ALTER TABLE sgi_certificate_file_references
    ADD COLUMN draft_position INTEGER;
ALTER TABLE sgi_certificate_file_references
    ADD COLUMN detached_at TIMESTAMPTZ;
ALTER TABLE sgi_certificate_file_references
    ADD COLUMN idempotency_key TEXT;
ALTER TABLE sgi_certificate_file_references
    ADD COLUMN request_fingerprint TEXT;

UPDATE sgi_certificate_file_references
SET draft_position = 1
WHERE draft_position IS NULL AND detached_at IS NULL;

ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_collection_state_check
    CHECK (
        (detached_at IS NULL AND draft_position IS NOT NULL AND draft_position > 0)
        OR (detached_at IS NOT NULL AND draft_position IS NULL)
    );
ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_idempotency_pair_check
    CHECK ((idempotency_key IS NULL) = (request_fingerprint IS NULL));
ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_idempotency_key_check
    CHECK (idempotency_key IS NULL OR char_length(idempotency_key) BETWEEN 8 AND 200);
ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_request_fingerprint_check
    CHECK (request_fingerprint IS NULL OR request_fingerprint ~ '^[0-9a-f]{64}$');

CREATE UNIQUE INDEX sgi_certificate_file_references_active_position_unique
ON sgi_certificate_file_references (metadata_id, draft_position)
WHERE detached_at IS NULL;

CREATE UNIQUE INDEX sgi_certificate_file_references_idempotency_unique
ON sgi_certificate_file_references (metadata_id, user_id, idempotency_key)
WHERE idempotency_key IS NOT NULL;

CREATE INDEX sgi_certificate_file_references_active_collection_idx
ON sgi_certificate_file_references (metadata_id, user_id, draft_position)
WHERE detached_at IS NULL;

CREATE TABLE sgi_certificate_revision_files (
    revision_id TEXT NOT NULL REFERENCES sgi_certificate_revisions(revision_id),
    file_id TEXT NOT NULL REFERENCES sgi_certificate_file_references(file_id),
    position INTEGER NOT NULL,
    original_filename TEXT NOT NULL,
    storage_reference TEXT NOT NULL,
    content_hash_algorithm TEXT,
    content_hash TEXT,
    file_extension TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    file_mime_type TEXT NOT NULL,
    file_uploaded_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (revision_id, position),
    CONSTRAINT sgi_certificate_revision_files_file_unique
        UNIQUE (revision_id, file_id),
    CONSTRAINT sgi_certificate_revision_files_position_check
        CHECK (position BETWEEN 1 AND 5),
    CONSTRAINT sgi_certificate_revision_files_extension_check
        CHECK (file_extension IN ('pdf', 'jpg', 'jpeg', 'png')),
    CONSTRAINT sgi_certificate_revision_files_size_check
        CHECK (file_size_bytes > 0),
    CONSTRAINT sgi_certificate_revision_files_hash_algorithm_check
        CHECK (content_hash_algorithm IS NULL OR content_hash_algorithm = 'sha256-v1'),
    CONSTRAINT sgi_certificate_revision_files_hash_check
        CHECK (content_hash IS NULL OR content_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT sgi_certificate_revision_files_integrity_pair_check
        CHECK ((content_hash_algorithm IS NULL) = (content_hash IS NULL))
);

INSERT INTO sgi_certificate_revision_files (
    revision_id, file_id, position, original_filename, storage_reference,
    content_hash_algorithm, content_hash, file_extension, file_size_bytes,
    file_mime_type, file_uploaded_at
)
SELECT
    revision_id, file_id, 1, original_filename, storage_reference,
    content_hash_algorithm, content_hash, file_extension, file_size_bytes,
    file_mime_type, file_uploaded_at
FROM sgi_certificate_revisions;

CREATE INDEX sgi_certificate_revision_files_file_idx
ON sgi_certificate_revision_files (file_id);

CREATE TRIGGER sgi_certificate_revision_files_immutable_trigger
BEFORE UPDATE OR DELETE ON sgi_certificate_revision_files
FOR EACH ROW EXECUTE FUNCTION sgi_protect_certificate_revision();
