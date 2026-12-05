-- Authorized rollback-logical operation for the representative capability.
-- It preserves the row, history and all application data. It is not a Flyway
-- down migration and must only be run under the runbook's human authority.
DO $$
BEGIN
    UPDATE sgi_schema_capabilities
    SET phase = 'ROLLED_BACK',
        active = FALSE,
        updated_at = NOW()
    WHERE capability_key = 'formal_schema_authority'
      AND phase = 'ACTIVE'
      AND active = TRUE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'active schema capability was not found for logical rollback';
    END IF;
END $$;
