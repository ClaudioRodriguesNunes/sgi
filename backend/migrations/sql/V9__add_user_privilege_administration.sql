-- Additive privilege administration aggregate for OV1-07.
-- Existing administrators receive state/version rows, never implicit capability grants.

CREATE TABLE IF NOT EXISTS sgi_user_privilege_states (
    user_id TEXT PRIMARY KEY REFERENCES sgi_user_accounts(user_id),
    version BIGINT NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_user_privilege_states_version_check CHECK (version >= 1)
);

CREATE TABLE IF NOT EXISTS sgi_user_capability_grants (
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id),
    capability TEXT NOT NULL,
    active BOOLEAN NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (user_id, capability),
    CONSTRAINT sgi_user_capability_grants_capability_check CHECK (
        capability IN (
            'SUBMIT_OWN_CERTIFICATES',
            'VALIDATE_CERTIFICATES',
            'MANAGE_INSTITUTIONAL_FOLLOWUP',
            'PARAMETERIZE_COURSE_RULES',
            'PUBLISH_COURSE_RULES',
            'MANAGE_COURSES_AND_GRADES',
            'VIEW_OPERATIONAL_REPORTS',
            'EXPORT_DATA',
            'VIEW_DASHBOARDS',
            'MANAGE_USERS_AND_DELEGATIONS',
            'VIEW_AUDIT',
            'REPROCESS_TASKS',
            'MANAGE_RETENTION',
            'AUTHORIZE_RETROACTIVE_RECALCULATION'
        )
    ),
    CONSTRAINT sgi_user_capability_grants_revocation_check CHECK (
        (active AND revoked_at IS NULL) OR (NOT active AND revoked_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS sgi_user_capability_grants_active_idx
ON sgi_user_capability_grants (user_id, capability)
WHERE active;

INSERT INTO sgi_user_privilege_states (user_id, version, updated_at)
SELECT account.user_id, 1, NOW()
FROM sgi_user_accounts AS account
WHERE account.profile IN ('VALIDADOR', 'ADMINISTRADOR')
ON CONFLICT (user_id) DO NOTHING;
