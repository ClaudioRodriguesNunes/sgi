-- Phase: cutover.
-- Contract is completed in application code by removing startup DDL/seed.
DO $$
BEGIN
    UPDATE sgi_schema_capabilities
    SET phase = 'ACTIVE',
        active = TRUE,
        updated_at = NOW()
    WHERE capability_key = 'formal_schema_authority'
      AND phase = 'PREPARED'
      AND active = FALSE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'validated schema capability is not ready for cutover';
    END IF;
END $$;
