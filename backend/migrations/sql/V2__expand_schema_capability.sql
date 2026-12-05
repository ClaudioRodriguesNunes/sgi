-- Phase: expand.
-- Adds infrastructure-only state used to exercise governed phase transitions.
CREATE TABLE sgi_schema_capabilities (
    capability_key TEXT PRIMARY KEY,
    phase TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT FALSE,
    introduced_version TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT sgi_schema_capabilities_phase_check
        CHECK (phase IN ('PREPARED', 'ACTIVE', 'ROLLED_BACK')),
    CONSTRAINT sgi_schema_capabilities_active_check
        CHECK (
            (phase = 'ACTIVE' AND active = TRUE)
            OR (phase <> 'ACTIVE' AND active = FALSE)
        )
);
