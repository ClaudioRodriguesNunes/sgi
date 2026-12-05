-- Phase: backfill.
-- Idempotent and restart-safe: rerun does not overwrite a later phase.
INSERT INTO sgi_schema_capabilities (
    capability_key,
    phase,
    active,
    introduced_version,
    created_at,
    updated_at
) VALUES (
    'formal_schema_authority',
    'PREPARED',
    FALSE,
    '2',
    NOW(),
    NOW()
)
ON CONFLICT (capability_key) DO NOTHING;
