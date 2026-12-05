-- Forward-fix after a governed logical rollback. Preserves the same row/data.
DO $$
BEGIN
    UPDATE sgi_schema_capabilities
    SET phase = 'ACTIVE',
        active = TRUE,
        updated_at = NOW()
    WHERE capability_key = 'formal_schema_authority'
      AND phase = 'ROLLED_BACK'
      AND active = FALSE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'rolled-back schema capability was not found for forward-fix';
    END IF;
END $$;
