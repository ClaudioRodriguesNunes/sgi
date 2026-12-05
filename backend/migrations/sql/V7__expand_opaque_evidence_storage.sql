-- OV1-05: expand opaque storage metadata without inventing hashes for legacy bytes.
ALTER TABLE sgi_certificate_file_references
    ADD COLUMN IF NOT EXISTS storage_reference TEXT;
ALTER TABLE sgi_certificate_file_references
    ADD COLUMN IF NOT EXISTS content_hash_algorithm TEXT;
ALTER TABLE sgi_certificate_file_references
    ADD COLUMN IF NOT EXISTS content_hash TEXT;

ALTER TABLE sgi_certificate_file_references
    ALTER COLUMN storage_path DROP NOT NULL;

UPDATE sgi_certificate_file_references
SET storage_reference =
    'legacy_v0_' ||
    translate(
        rtrim(encode(convert_to(file_id, 'UTF8'), 'base64'), '='),
        '/+',
        '_-'
    )
WHERE storage_reference IS NULL;

ALTER TABLE sgi_certificate_file_references
    ALTER COLUMN storage_reference SET NOT NULL;

ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_storage_reference_check
    CHECK (
        storage_reference ~ '^(ev1_[0-9a-f]{32}|legacy_v0_[A-Za-z0-9_-]+)$'
    );

ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_hash_algorithm_check
    CHECK (
        content_hash_algorithm IS NULL
        OR content_hash_algorithm = 'sha256-v1'
    );

ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_hash_check
    CHECK (
        content_hash IS NULL
        OR content_hash ~ '^[0-9a-f]{64}$'
    );

ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_integrity_pair_check
    CHECK (
        (content_hash_algorithm IS NULL) = (content_hash IS NULL)
    );

ALTER TABLE sgi_certificate_file_references
    ADD CONSTRAINT sgi_certificate_file_references_new_object_check
    CHECK (
        storage_reference NOT LIKE 'ev1\_%' ESCAPE '\'
        OR (
            storage_path IS NULL
            AND content_hash_algorithm IS NOT NULL
            AND content_hash IS NOT NULL
        )
    );

CREATE UNIQUE INDEX IF NOT EXISTS
    sgi_certificate_file_references_storage_reference_unique
ON sgi_certificate_file_references (storage_reference);
