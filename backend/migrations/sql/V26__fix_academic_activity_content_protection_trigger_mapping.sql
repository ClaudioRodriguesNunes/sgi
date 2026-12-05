-- Correct the immutable-content guard for tables with different version links.
-- sgi_academic_activity_rules reaches the activity version through item_id.
CREATE OR REPLACE FUNCTION sgi_protect_academic_activity_content()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    old_version_id TEXT;
    new_version_id TEXT;
    old_item_id TEXT;
    new_item_id TEXT;
    version_status TEXT;
BEGIN
    IF TG_TABLE_NAME IN (
        'sgi_academic_activity_items',
        'sgi_academic_activity_global_rules'
    ) THEN
        old_version_id := to_jsonb(OLD) ->> 'activity_version_id';
        IF TG_OP = 'UPDATE' THEN
            new_version_id := to_jsonb(NEW) ->> 'activity_version_id';
        END IF;

        SELECT status INTO version_status
        FROM sgi_academic_activity_versions
        WHERE activity_version_id = old_version_id;
        IF version_status IS NULL THEN
            RAISE EXCEPTION 'academic activity version not found';
        END IF;
        IF version_status <> 'DRAFT' THEN
            RAISE EXCEPTION 'published academic activity content is immutable';
        END IF;

        IF TG_OP = 'UPDATE' AND new_version_id IS DISTINCT FROM old_version_id THEN
            SELECT status INTO version_status
            FROM sgi_academic_activity_versions
            WHERE activity_version_id = new_version_id;
            IF version_status IS NULL THEN
                RAISE EXCEPTION 'academic activity version not found';
            END IF;
            IF version_status <> 'DRAFT' THEN
                RAISE EXCEPTION 'published academic activity content is immutable';
            END IF;
        END IF;
    ELSIF TG_TABLE_NAME = 'sgi_academic_activity_rules' THEN
        old_item_id := to_jsonb(OLD) ->> 'item_id';
        IF TG_OP = 'UPDATE' THEN
            new_item_id := to_jsonb(NEW) ->> 'item_id';
        END IF;

        SELECT version_row.status INTO version_status
        FROM sgi_academic_activity_versions AS version_row
        JOIN sgi_academic_activity_items AS item_row
          ON item_row.activity_version_id = version_row.activity_version_id
        WHERE item_row.item_id = old_item_id;
        IF version_status IS NULL THEN
            RAISE EXCEPTION 'academic activity version not found';
        END IF;
        IF version_status <> 'DRAFT' THEN
            RAISE EXCEPTION 'published academic activity content is immutable';
        END IF;

        IF TG_OP = 'UPDATE' AND new_item_id IS DISTINCT FROM old_item_id THEN
            SELECT version_row.status INTO version_status
            FROM sgi_academic_activity_versions AS version_row
            JOIN sgi_academic_activity_items AS item_row
              ON item_row.activity_version_id = version_row.activity_version_id
            WHERE item_row.item_id = new_item_id;
            IF version_status IS NULL THEN
                RAISE EXCEPTION 'academic activity version not found';
            END IF;
            IF version_status <> 'DRAFT' THEN
                RAISE EXCEPTION 'published academic activity content is immutable';
            END IF;
        END IF;
    ELSE
        RAISE EXCEPTION 'unsupported academic activity content table: %', TG_TABLE_NAME;
    END IF;

    RETURN COALESCE(NEW, OLD);
END;
$$;
