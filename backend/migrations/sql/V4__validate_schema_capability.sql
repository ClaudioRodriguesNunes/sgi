-- Phase: validate.
-- A raised exception aborts this migration and blocks cutover V5.
DO $$
DECLARE
    capability_count INTEGER;
    grade_count INTEGER;
    requirement_count INTEGER;
    category_count INTEGER;
    subcategory_count INTEGER;
    rule_count INTEGER;
BEGIN
    SELECT COUNT(*) INTO capability_count
    FROM sgi_schema_capabilities
    WHERE capability_key = 'formal_schema_authority'
      AND phase = 'PREPARED'
      AND active = FALSE
      AND introduced_version = '2';

    IF capability_count <> 1 THEN
        RAISE EXCEPTION 'schema capability precondition failed';
    END IF;

    SELECT COUNT(*) INTO grade_count
    FROM sgi_curriculum_grades
    WHERE grade_id IN (
        'grade-ciencia-computacao-v0',
        'grade-ciencia-computacao-2023'
    ) AND active = TRUE;

    SELECT COUNT(*) INTO requirement_count
    FROM sgi_curricular_requirements
    WHERE nature = 'AC' AND active = TRUE;

    SELECT COUNT(*) INTO category_count
    FROM sgi_activity_categories
    WHERE nature = 'AC' AND active = TRUE;

    SELECT COUNT(*) INTO subcategory_count
    FROM sgi_activity_subcategories
    WHERE active = TRUE;

    SELECT COUNT(*) INTO rule_count
    FROM sgi_curricular_rules
    WHERE nature = 'AC' AND active = TRUE;

    IF grade_count <> 2
       OR requirement_count <> 2
       OR category_count <> 36
       OR subcategory_count <> 6
       OR rule_count <> 41 THEN
        RAISE EXCEPTION 'governed reference seed validation failed';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM sgi_curricular_requirements
        WHERE nature = 'ACEX' AND active = TRUE
    ) OR EXISTS (
        SELECT 1
        FROM sgi_curricular_rules
        WHERE nature = 'ACEX' AND active = TRUE
    ) OR EXISTS (
        SELECT 1
        FROM sgi_activity_categories
        WHERE nature = 'ACEX' AND active = TRUE
    ) THEN
        RAISE EXCEPTION 'active ACEX state is outside OV1-03 cutover preconditions';
    END IF;
END $$;
