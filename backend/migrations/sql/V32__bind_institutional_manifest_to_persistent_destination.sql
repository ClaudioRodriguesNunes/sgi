-- CAT-PED/P06: non-secret identity used to bind a manifest to this destination.
CREATE TABLE sgi_institutional_catalog_destination_identity (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    destination_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO sgi_institutional_catalog_destination_identity (singleton, destination_id)
VALUES (TRUE, md5(random()::text || clock_timestamp()::text)::uuid);

ALTER TABLE sgi_institutional_catalog_import_runs
    ADD COLUMN approved_manifest_sha256 TEXT NOT NULL DEFAULT repeat('0', 64)
    CHECK (approved_manifest_sha256 ~ '^[0-9a-f]{64}$');
