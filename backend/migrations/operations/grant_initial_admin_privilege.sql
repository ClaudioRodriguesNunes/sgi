-- Human-governed cutover helper for an existing database.
-- Run only after setting psql variables admin_user_id and authorization_reference.
-- Example (values intentionally synthetic):
-- psql ... -v admin_user_id='opaque-user-id' -v authorization_reference='approved-record'
--            -f backend/migrations/operations/grant_initial_admin_privilege.sql

\set ON_ERROR_STOP on

BEGIN;

SELECT set_config('sgi.cutover.admin_user_id', :'admin_user_id', true);
SELECT set_config(
    'sgi.cutover.authorization_reference',
    :'authorization_reference',
    true
);

DO $cutover$
BEGIN
    IF char_length(current_setting('sgi.cutover.authorization_reference')) NOT BETWEEN 1 AND 120
       OR current_setting('sgi.cutover.authorization_reference') !~ '^[A-Za-z0-9._:/-]+$'
    THEN
        RAISE EXCEPTION 'The authorization reference must be an opaque 1-120 character identifier.';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM sgi_user_accounts
        WHERE user_id = current_setting('sgi.cutover.admin_user_id')
          AND profile = 'ADMINISTRADOR'
          AND status = 'ATIVA'
          AND active
    ) THEN
        RAISE EXCEPTION 'The nominated target is not an active administrator.';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM sgi_user_capability_grants
        WHERE capability = 'MANAGE_USERS_AND_DELEGATIONS'
          AND active
          AND user_id <> current_setting('sgi.cutover.admin_user_id')
    ) THEN
        RAISE EXCEPTION 'Another active initial management grant already exists.';
    END IF;
END
$cutover$;

INSERT INTO sgi_user_privilege_states (user_id, version, updated_at)
VALUES (current_setting('sgi.cutover.admin_user_id'), 1, NOW())
ON CONFLICT (user_id) DO NOTHING;

DO $cutover_grant$
DECLARE
    changed_rows INTEGER;
BEGIN
    INSERT INTO sgi_user_capability_grants (
        user_id, capability, active, granted_at, revoked_at, updated_at
    ) VALUES (
        current_setting('sgi.cutover.admin_user_id'),
        'MANAGE_USERS_AND_DELEGATIONS', TRUE, NOW(), NULL, NOW()
    )
    ON CONFLICT (user_id, capability) DO UPDATE SET
        active = TRUE,
        granted_at = EXCLUDED.granted_at,
        revoked_at = NULL,
        updated_at = EXCLUDED.updated_at
    WHERE NOT sgi_user_capability_grants.active;

    GET DIAGNOSTICS changed_rows = ROW_COUNT;
    IF changed_rows = 1 THEN
        UPDATE sgi_user_privilege_states
        SET version = version + 1, updated_at = NOW()
        WHERE user_id = current_setting('sgi.cutover.admin_user_id');

        INSERT INTO sgi_audit_events (
            event_id, actor_kind, actor_user_id, occurred_at, action_type, detail,
            entity_type, entity_id, result, correlation_id
        ) VALUES (
            gen_random_uuid()::text,
            'SYSTEM',
            NULL,
            NOW(),
            'CAPABILITY_GRANTED',
            'entity=user_privilege;capability=MANAGE_USERS_AND_DELEGATIONS;before=INACTIVE;after=ACTIVE;origin=GOVERNED_CUTOVER;authorization_reference=' || current_setting('sgi.cutover.authorization_reference'),
            'user_privilege',
            current_setting('sgi.cutover.admin_user_id'),
            'SUCCESS',
            gen_random_uuid()::text
        );
    END IF;
END
$cutover_grant$;

COMMIT;
