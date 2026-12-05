from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from backend.migrations.schema_guard import (
    EXPECTED_SCHEMA_VERSION,
    EXPECTED_V0_FINGERPRINT,
    MANAGED_TABLES,
    SchemaStateError,
    assert_schema_current,
    fingerprint_digest,
    fingerprint_payload,
    inspect_schema,
)
from backend.tests.migration_support import run_flyway
from backend.tests.postgres_support import (
    PostgresTestCluster,
    PostgresTestSupportError,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = PROJECT_ROOT / "backend" / "migrations"


class SchemaGuardContractTests(unittest.TestCase):
    def test_guard_tracks_latest_migration_and_managed_tables(self) -> None:
        migration_versions = {
            int(path.name.removeprefix("V").split("__", 1)[0])
            for path in (MIGRATIONS / "sql").glob("V*__*.sql")
        }

        self.assertEqual(EXPECTED_SCHEMA_VERSION, str(max(migration_versions)))
        self.assertTrue(
            {
                "sgi_submission_deadline_policies",
                "sgi_course_configuration_copies",
                "sgi_curriculum_migrations",
                "sgi_certificate_revisions",
                "sgi_certificate_revision_files",
                "sgi_certificate_duplicate_evidence_snapshots",
                "sgi_certificate_duplicate_assessments",
                "sgi_report_executions",
                "sgi_report_execution_courses",
                "sgi_report_snapshot_chunks",
                "sgi_report_exports",
                "sgi_report_export_courses",
                "sgi_academic_activities",
                "sgi_academic_activity_versions",
                "sgi_academic_activity_global_rules",
                "sgi_academic_legacy_provenance",
            }.issubset(MANAGED_TABLES)
        )


class SchemaMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.cluster.stop()
        except PostgresTestSupportError as exc:
            if exc.classification != "DIRECTORY_OR_ACL":
                raise

    def _schema(self, prefix: str) -> str:
        schema = f"{prefix}_{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn, autocommit=True) as connection:
            connection.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema))
            )
        self.addCleanup(self._drop_schema, schema)
        return schema

    def _drop_schema(self, schema: str) -> None:
        with psycopg.connect(self.cluster.dsn, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema)
                )
            )

    def _execute_sql_file(self, schema: str, path: Path) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
            )
            connection.execute(path.read_text(encoding="utf-8"))
            connection.commit()

    def _latest_version(self, schema: str) -> str | None:
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                sql.SQL(
                    "SELECT version FROM {}.flyway_schema_history "
                    "WHERE success = TRUE ORDER BY installed_rank DESC LIMIT 1"
                ).format(sql.Identifier(schema))
            ).fetchone()
            return None if row is None else row["version"]

    def test_empty_database_migrates_to_current_and_rerun_is_noop(self) -> None:
        schema = self._schema("sgi_empty")
        before = inspect_schema(self.cluster.dsn, schema=schema)

        first = run_flyway(self.cluster.dsn, schema=schema)
        second = run_flyway(self.cluster.dsn, schema=schema)
        after = inspect_schema(self.cluster.dsn, schema=schema)

        self.assertEqual(before.state, "EMPTY")
        self.assertEqual(first.exit_code, 0, first.stderr)
        self.assertEqual(second.exit_code, 0, second.stderr)
        second_report = json.loads(second.stdout)
        self.assertEqual(second_report["migrationsExecuted"], 0)
        self.assertEqual(after.state, "MANAGED")
        self.assertEqual(after.current_version, EXPECTED_SCHEMA_VERSION)
        assert_schema_current(self.cluster.dsn, schema=schema)

    def test_v30_schema_guard_detects_evidence_integrity_drift(self) -> None:
        schema = self._schema("sgi_v30_guard")
        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)
        assert_schema_current(self.cluster.dsn, schema=schema)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("ALTER TABLE {}.sgi_academic_submission_evidence DISABLE TRIGGER sgi_academic_submission_evidence_links_immutable_trigger").format(
                    sql.Identifier(schema)
                )
            )
            connection.commit()
        with self.assertRaises(SchemaStateError):
            assert_schema_current(self.cluster.dsn, schema=schema)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("ALTER TABLE {}.sgi_academic_submission_evidence ENABLE TRIGGER sgi_academic_submission_evidence_links_immutable_trigger").format(
                    sql.Identifier(schema)
                )
            )
            connection.execute(
                sql.SQL(
                    """
                    CREATE OR REPLACE FUNCTION {}.sgi_protect_academic_submission_evidence_links()
                    RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        RETURN NEW;
                    END;
                    $$
                    """
                ).format(sql.Identifier(schema))
            )
            connection.commit()
        with self.assertRaises(SchemaStateError):
            assert_schema_current(self.cluster.dsn, schema=schema)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("DROP TRIGGER sgi_academic_submission_evidence_links_immutable_trigger ON {}.sgi_academic_submission_evidence").format(
                    sql.Identifier(schema)
                )
            )
            connection.commit()
        with self.assertRaises(SchemaStateError):
            assert_schema_current(self.cluster.dsn, schema=schema)

    def test_v26_repairs_v25_trigger_mapping_and_preserves_all_guards(self) -> None:
        schema = self._schema("sgi_activity_content_guard")
        to_v25 = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=25", "migrate"),
        )
        self.assertEqual(to_v25.exit_code, 0, to_v25.stderr)

        version_id = f"v26-version-{uuid4().hex}"
        item_id = f"v26-item-{uuid4().hex}"
        rule_id = f"v26-rule-{uuid4().hex}"
        global_rule_id = f"v26-global-rule-{uuid4().hex}"
        activity_id = f"v26-activity-{uuid4().hex}"
        author_id = f"v26-author-{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            connection.execute(
                """
                INSERT INTO sgi_user_accounts (
                    user_id, name, email, profile, password_hash, status, active,
                    created_at, updated_at
                ) VALUES (%s, 'V26 Author', %s, 'ADMINISTRADOR', 'not-a-login-credential',
                          'ATIVA', TRUE, NOW(), NOW())
                """,
                (author_id, f"{author_id}@example.invalid"),
            )
            connection.execute(
                """
                INSERT INTO sgi_academic_activities (
                    activity_id, course_id, grade_id, name, description,
                    required_hours, state, created_by, created_at, updated_at
                ) VALUES (%s, 'curso-ciencia-computacao', 'grade-ciencia-computacao-2023',
                          'V26 activity', NULL, 20, 'DRAFT', %s, NOW(), NOW())
                """,
                (activity_id, author_id),
            )
            connection.execute(
                """
                INSERT INTO sgi_academic_activity_versions (
                    activity_version_id, activity_id, version_number, status,
                    checksum, canonical_content, effective_from, authored_by, authored_at
                ) VALUES (%s, %s, 1, 'DRAFT', repeat('a', 64),
                          '{"title":"V26"}'::jsonb, NOW(), %s, NOW())
                """,
                (version_id, activity_id, author_id),
            )
            connection.execute(
                """
                INSERT INTO sgi_academic_activity_items (
                    item_id, activity_version_id, name, description, created_at
                ) VALUES (%s, %s, 'V26 item', NULL, NOW())
                """,
                (item_id, version_id),
            )
            connection.execute(
                """
                INSERT INTO sgi_academic_activity_rules (
                    activity_rule_id, item_id, rule_kind, rule_content, created_at
                ) VALUES (%s, %s, 'MAX_HOURS', '{"value":20}'::jsonb, NOW())
                """,
                (rule_id, item_id),
            )
            connection.execute(
                """
                INSERT INTO sgi_academic_activity_global_rules (
                    global_rule_id, activity_version_id, rule_kind, rule_content, created_at
                ) VALUES (%s, %s, 'TOTAL_HOURS', '{"value":20}'::jsonb, NOW())
                """,
                (global_rule_id, version_id),
            )
            connection.commit()

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            with self.assertRaises(psycopg.errors.UndefinedColumn):
                connection.execute(
                    "DELETE FROM sgi_academic_activity_rules WHERE activity_rule_id = %s",
                    (rule_id,),
                )
            connection.rollback()

        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)
        self.assertEqual(self._latest_version(schema), EXPECTED_SCHEMA_VERSION)

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            trigger_rows = connection.execute(
                """
                SELECT DISTINCT trigger_name, event_object_table, action_statement
                FROM information_schema.triggers
                WHERE trigger_schema = current_schema()
                  AND trigger_name IN (
                      'sgi_academic_activity_items_protected_trigger',
                      'sgi_academic_activity_rules_protected_trigger',
                      'sgi_academic_activity_global_rules_protected_trigger'
                  )
                ORDER BY trigger_name
                """
            ).fetchall()
            function_definition = connection.execute(
                "SELECT pg_get_functiondef('sgi_protect_academic_activity_content()'::regprocedure)"
            ).fetchone()["pg_get_functiondef"]
            self.assertEqual(
                [(row["trigger_name"], row["event_object_table"]) for row in trigger_rows],
                [
                    (
                        "sgi_academic_activity_global_rules_protected_trigger",
                        "sgi_academic_activity_global_rules",
                    ),
                    (
                        "sgi_academic_activity_items_protected_trigger",
                        "sgi_academic_activity_items",
                    ),
                    (
                        "sgi_academic_activity_rules_protected_trigger",
                        "sgi_academic_activity_rules",
                    ),
                ],
            )
            self.assertTrue(all("sgi_protect_academic_activity_content" in row["action_statement"] for row in trigger_rows))
            self.assertNotIn("COALESCE(NEW.activity_version_id", function_definition)
            connection.execute(
                "DELETE FROM sgi_academic_activity_rules WHERE activity_rule_id = %s",
                (rule_id,),
            )
            connection.execute(
                "DELETE FROM sgi_academic_activity_global_rules WHERE global_rule_id = %s",
                (global_rule_id,),
            )
            connection.execute(
                "DELETE FROM sgi_academic_activity_items WHERE item_id = %s",
                (item_id,),
            )
            connection.commit()

        assert_schema_current(self.cluster.dsn, schema=schema)

    def test_v22_persists_independent_activities_without_interpreting_legacy_rows(self) -> None:
        schema = self._schema("sgi_ac_foundation")
        to_v21 = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=21", "migrate"),
        )
        self.assertEqual(to_v21.exit_code, 0, to_v21.stderr)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            connection.execute(
                """
                INSERT INTO sgi_user_accounts (
                    user_id, name, email, status, active, created_at, updated_at
                ) VALUES ('v22-author', 'V22 Author', 'v22-author@example.test',
                          'ACTIVE', TRUE, NOW(), NOW());
                INSERT INTO sgi_curricular_requirements (
                    requirement_id, grade_id, nature, required_hours, mandatory,
                    active, created_at, updated_at
                ) VALUES ('v22-legacy-acex', 'grade-ciencia-computacao-2023', 'ACEX',
                          24, TRUE, TRUE, NOW(), NOW());
                """
            )
            connection.commit()

        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            connection.execute(
                """
                INSERT INTO sgi_academic_activities (
                    activity_id, course_id, grade_id, name, description,
                    required_hours, state, created_by, created_at, updated_at
                ) VALUES
                    ('v22-activity-1', 'curso-ciencia-computacao',
                     'grade-ciencia-computacao-2023', 'Monitoria', NULL, 20,
                     'DRAFT', 'v22-author', NOW(), NOW()),
                    ('v22-activity-2', 'curso-ciencia-computacao',
                     'grade-ciencia-computacao-2023', 'Iniciação científica', NULL, 60,
                     'DRAFT', 'v22-author', NOW(), NOW());
                INSERT INTO sgi_academic_activity_versions (
                    activity_version_id, activity_id, version_number, status,
                    checksum, canonical_content, effective_from, authored_by, authored_at
                ) VALUES
                    ('v22-version-1', 'v22-activity-1', 1, 'ACTIVE', repeat('a', 64),
                     '{"title":"Monitoria"}'::jsonb, NOW(), 'v22-author', NOW()),
                    ('v22-version-2', 'v22-activity-2', 1, 'DRAFT', repeat('b', 64),
                     '{"title":"Iniciação científica"}'::jsonb, NOW(), 'v22-author', NOW());
                INSERT INTO sgi_academic_activity_global_rules (
                    global_rule_id, activity_version_id, rule_kind, rule_content, created_at
                ) VALUES ('v22-global-rule', 'v22-version-1', 'MAX_HOURS', '{"hours":20}'::jsonb, NOW());
                """
            )
            connection.commit()
            legacy = connection.execute(
                """
                SELECT compatibility_status, legacy_nature, target_activity_id,
                       source_snapshot ->> 'requirement_id' AS requirement_id
                FROM sgi_academic_legacy_provenance
                WHERE legacy_record_id = 'v22-legacy-acex'
                """
            ).fetchone()
            activities = connection.execute(
                "SELECT COUNT(*) FROM sgi_academic_activities WHERE grade_id = 'grade-ciencia-computacao-2023'"
            ).fetchone()
            with self.assertRaises(psycopg.Error):
                connection.execute(
                    "UPDATE sgi_academic_activity_versions SET canonical_content = '{}'::jsonb "
                    "WHERE activity_version_id = 'v22-version-1'"
                )
                connection.commit()
            connection.rollback()

        self.assertEqual(legacy, ("PRESERVED_UNMAPPED", "ACEX", None, "v22-legacy-acex"))
        self.assertEqual(activities, (2,))

    def test_v13_allows_pending_approval_attribution_to_be_null(self) -> None:
        schema = self._schema("sgi_approval_attribution")
        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            columns = connection.execute(
                """
                SELECT column_name, is_nullable
                FROM information_schema.columns
                WHERE table_schema = %s
                  AND table_name = 'sgi_academic_rule_versions'
                  AND column_name IN ('approved_by', 'approved_at')
                ORDER BY column_name
                """,
                (schema,),
            ).fetchall()
            constraint = connection.execute(
                """
                SELECT convalidated
                FROM pg_constraint
                WHERE conname = 'sgi_academic_rule_versions_approval_attribution_check'
                  AND conrelid = %s::regclass
                """,
                (f"{schema}.sgi_academic_rule_versions",),
            ).fetchone()

        self.assertEqual(
            [(row["column_name"], row["is_nullable"]) for row in columns],
            [("approved_at", "YES"), ("approved_by", "YES")],
        )
        self.assertIsNotNone(constraint)
        self.assertFalse(constraint["convalidated"])

    def test_v14_installs_immutable_revision_contract(self) -> None:
        schema = self._schema("sgi_certificate_revisions")
        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            columns = connection.execute(
                """
                SELECT column_name, is_nullable
                FROM information_schema.columns
                WHERE table_schema = %s
                  AND table_name = 'sgi_certificate_revisions'
                  AND column_name IN (
                      'revision_id', 'revision_number', 'project_condition',
                      'scholarship_condition', 'academic_calculation_snapshot',
                      'storage_reference'
                  )
                ORDER BY column_name
                """,
                (schema,),
            ).fetchall()
            trigger = connection.execute(
                """
                SELECT 1
                FROM information_schema.triggers
                WHERE trigger_schema = %s
                  AND event_object_table = 'sgi_certificate_revisions'
                  AND trigger_name = 'sgi_certificate_revisions_immutable_trigger'
                LIMIT 1
                """,
                (schema,),
            ).fetchone()

        self.assertEqual(len(columns), 6)
        self.assertTrue(all(row["is_nullable"] == "NO" for row in columns))
        self.assertIsNotNone(trigger)

    def test_v15_upgrades_v14_collection_and_revision_backfill_without_invention(
        self,
    ) -> None:
        schema = self._schema("sgi_evidence_collections")
        to_v13 = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=13", "migrate"),
        )
        self.assertEqual(to_v13.exit_code, 0, to_v13.stderr)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
            )
            connection.execute(
                """
                INSERT INTO sgi_user_accounts (
                    user_id, name, email, status, active, created_at, updated_at
                ) VALUES (
                    'v15-user', 'V15 User', 'v15-user@example.test',
                    'ACTIVE', TRUE, NOW(), NOW()
                );
                INSERT INTO sgi_academic_profiles (
                    profile_id, user_id, course_id, grade_id, enrollment,
                    current_period, academic_status, admission_year,
                    created_at, updated_at
                ) VALUES (
                    'v15-profile', 'v15-user', 'curso-ciencia-computacao',
                    'grade-ciencia-computacao-2023', 'V15-UPGRADE', 3,
                    'ATIVO', 2023, NOW(), NOW()
                );
                INSERT INTO sgi_academic_rule_versions (
                    rule_version_id, course_id, grade_id, version_number,
                    checksum, canonical_content, effective_from, status,
                    approved_by, approved_at, created_at
                ) VALUES (
                    'v15-rule', 'curso-ciencia-computacao',
                    'grade-ciencia-computacao-2023', 1, repeat('b', 64),
                    '{}'::jsonb, NOW(), 'PENDING_ACTIVATION', 'v15-user',
                    NOW(), NOW()
                );
                INSERT INTO sgi_certificate_metadata_drafts (
                    metadata_id, user_id, profile_id, course_id, grade_id,
                    category_id, category_nature, activity_title, declared_hours,
                    realization_month, realization_year, reference_semester,
                    responsible_institution, proof_type, status, version,
                    lifecycle_status, created_at, updated_at
                ) VALUES (
                    'v15-metadata', 'v15-user', 'v15-profile',
                    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023',
                    'AC_NOVA_01', 'AC', 'V15 upgrade evidence', 2, 1, 2026,
                    '2026.1', 'UFF', 'CERTIFICADO', 'METADADOS_PREENCHIDOS', 2,
                    'SUBMITTED', NOW(), NOW()
                );
                INSERT INTO sgi_certificate_file_references (
                    file_id, metadata_id, user_id, original_filename,
                    stored_filename, storage_path, storage_reference,
                    content_hash_algorithm, content_hash, extension,
                    size_bytes, mime_type, uploaded_at
                ) VALUES (
                    'v15-file', 'v15-metadata', 'v15-user', 'v15.pdf',
                    'v15.bin', NULL, 'ev1_0123456789abcdef0123456789abcdef',
                    'sha256-v1', repeat('a', 64), 'pdf', 321,
                    'application/pdf', NOW()
                );
                INSERT INTO sgi_submitted_certificates (
                    certificate_id, metadata_id, file_id, user_id, profile_id,
                    course_id, grade_id, docente_status, institutional_status,
                    academic_rule_version_id, academic_rule_checksum,
                    academic_calculation_snapshot, submitted_at
                ) VALUES (
                    'v15-certificate', 'v15-metadata', 'v15-file', 'v15-user',
                    'v15-profile', 'curso-ciencia-computacao',
                    'grade-ciencia-computacao-2023', 'SUBMETIDO',
                    'SEM_ENCAMINHAMENTO_INSTITUCIONAL',
                    (SELECT rule_version_id FROM sgi_academic_rule_versions
                     ORDER BY created_at LIMIT 1),
                    (SELECT checksum FROM sgi_academic_rule_versions
                     ORDER BY created_at LIMIT 1),
                    jsonb_build_object(
                        'schema_version', 1,
                        'course', jsonb_build_object(),
                        'grade', jsonb_build_object(),
                        'validity', jsonb_build_object(),
                        'category', jsonb_build_object(),
                        'subcategory', NULL,
                        'nature', 'AC',
                        'calculation_parameters', jsonb_build_object(),
                        'limits', jsonb_build_object(),
                        'minimum_required_hours', 0,
                        'declared_hours', 2,
                        'calculated_hours', 2,
                        'approved_hours', 0,
                        'manual_adjustment_hours', 0,
                        'manual_adjustment_justification', NULL,
                        'applied_by_user_id', 'v15-user',
                        'applied_at', NOW()
                    ),
                    NOW()
                )
                """
            )
            connection.commit()

        to_v14 = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=14", "migrate"),
        )
        self.assertEqual(to_v14.exit_code, 0, to_v14.stdout or to_v14.stderr)
        to_v15 = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(to_v15.exit_code, 0, to_v15.stderr)
        rerun = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(rerun.exit_code, 0, rerun.stderr)
        self.assertEqual(json.loads(rerun.stdout)["migrationsExecuted"], 0)

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            current = connection.execute(
                sql.SQL(
                    "SELECT draft_position, detached_at, idempotency_key, "
                    "request_fingerprint FROM {}.sgi_certificate_file_references "
                    "WHERE file_id = 'v15-file'"
                ).format(sql.Identifier(schema))
            ).fetchone()
            historical = connection.execute(
                sql.SQL(
                    "SELECT position, original_filename, storage_reference, "
                    "content_hash_algorithm, content_hash, file_extension, "
                    "file_size_bytes, file_mime_type FROM "
                    "{}.sgi_certificate_revision_files WHERE file_id = 'v15-file'"
                ).format(sql.Identifier(schema))
            ).fetchone()
            trigger = connection.execute(
                """
                SELECT 1
                FROM information_schema.triggers
                WHERE trigger_schema = %s
                  AND event_object_table = 'sgi_certificate_revision_files'
                  AND trigger_name = 'sgi_certificate_revision_files_immutable_trigger'
                """,
                (schema,),
            ).fetchone()

        self.assertEqual(current["draft_position"], 1)
        self.assertIsNone(current["detached_at"])
        self.assertIsNone(current["idempotency_key"])
        self.assertIsNone(current["request_fingerprint"])
        self.assertEqual(historical["position"], 1)
        self.assertEqual(historical["original_filename"], "v15.pdf")
        self.assertEqual(
            historical["storage_reference"],
            "ev1_0123456789abcdef0123456789abcdef",
        )
        self.assertEqual(historical["content_hash_algorithm"], "sha256-v1")
        self.assertEqual(historical["content_hash"], "a" * 64)
        self.assertEqual(historical["file_extension"], "pdf")
        self.assertEqual(historical["file_size_bytes"], 321)
        self.assertEqual(historical["file_mime_type"], "application/pdf")
        self.assertIsNotNone(trigger)
        validation = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("validate",),
        )
        self.assertEqual(validation.exit_code, 0, validation.stderr)

    def test_equivalent_v0_is_baselined_without_reapplying_v1(self) -> None:
        schema = self._schema("sgi_v0")
        self._execute_sql_file(schema, MIGRATIONS / "sql" / "V1__baseline_v0.sql")
        before = inspect_schema(self.cluster.dsn, schema=schema)

        baseline = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-baselineVersion=1", "-baselineDescription=SGI_V0", "baseline"),
        )
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            after_baseline_digest = fingerprint_digest(
                fingerprint_payload(connection, schema)
            )
        migrate = run_flyway(self.cluster.dsn, schema=schema)

        self.assertEqual(before.state, "V0_EQUIVALENT")
        self.assertEqual(before.fingerprint, EXPECTED_V0_FINGERPRINT)
        self.assertEqual(baseline.exit_code, 0, baseline.stderr)
        self.assertEqual(after_baseline_digest, before.fingerprint)
        self.assertEqual(migrate.exit_code, 0, migrate.stderr)
        self.assertEqual(self._latest_version(schema), EXPECTED_SCHEMA_VERSION)

    def test_inspection_refuses_unknown_application_table(self) -> None:
        schema = self._schema("sgi_unknown")
        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("CREATE TABLE {}.sgi_unknown_contract (id INTEGER)").format(
                    sql.Identifier(schema)
                )
            )
            connection.commit()

        inspected = inspect_schema(self.cluster.dsn, schema=schema)
        self.assertEqual(inspected.state, "UNKNOWN")
        self.assertEqual(inspected.action, "REFUSE_WITHOUT_MUTATION")
        self.assertEqual(inspected.safe_details, ("unexpected_application_tables=1",))

    def test_backfill_is_restart_safe_and_validate_blocks_cutover(self) -> None:
        schema = self._schema("sgi_phases")
        to_expand = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=2", "migrate"),
        )
        self.assertEqual(to_expand.exit_code, 0, to_expand.stderr)

        backfill = MIGRATIONS / "sql" / "V3__backfill_schema_capability.sql"
        self._execute_sql_file(schema, backfill)
        self._execute_sql_file(schema, backfill)
        with psycopg.connect(self.cluster.dsn) as connection:
            count = connection.execute(
                sql.SQL("SELECT COUNT(*) FROM {}.sgi_schema_capabilities").format(
                    sql.Identifier(schema)
                )
            ).fetchone()
        self.assertEqual(count, (1,))

        record_v3 = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=3", "migrate"),
        )
        self.assertEqual(record_v3.exit_code, 0, record_v3.stderr)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("DELETE FROM {}.sgi_schema_capabilities").format(
                    sql.Identifier(schema)
                )
            )
            connection.commit()

        blocked = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=4", "migrate"),
        )
        self.assertNotEqual(blocked.exit_code, 0)
        self.assertEqual(self._latest_version(schema), "3")

        self._execute_sql_file(schema, backfill)
        recovered = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(recovered.exit_code, 0, recovered.stderr)
        self.assertEqual(self._latest_version(schema), EXPECTED_SCHEMA_VERSION)

    def test_v7_preserves_legacy_path_without_inventing_integrity_hash(self) -> None:
        schema = self._schema("sgi_legacy_evidence")
        to_v6 = run_flyway(
            self.cluster.dsn,
            schema=schema,
            arguments=("-target=6", "migrate"),
        )
        self.assertEqual(to_v6.exit_code, 0, to_v6.stderr)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
            )
            connection.execute(
                """
                INSERT INTO sgi_user_accounts (
                    user_id, name, email, status, active, created_at, updated_at
                ) VALUES (
                    'legacy-evidence-user', 'Legacy Evidence',
                    'legacy-evidence@example.test', 'ACTIVE', TRUE, NOW(), NOW()
                );
                INSERT INTO sgi_academic_profiles (
                    profile_id, user_id, course_id, grade_id, enrollment,
                    current_period, academic_status, admission_year,
                    created_at, updated_at
                ) VALUES (
                    'legacy-evidence-profile', 'legacy-evidence-user',
                    'curso-ciencia-computacao', 'grade-ciencia-computacao-2023',
                    'LEGACY-EVIDENCE', 3, 'ATIVO', 2023, NOW(), NOW()
                );
                INSERT INTO sgi_certificate_metadata_drafts (
                    metadata_id, user_id, profile_id, course_id, grade_id,
                    category_id, category_nature, activity_title, declared_hours,
                    realization_month, realization_year, reference_semester,
                    responsible_institution, proof_type, status,
                    created_at, updated_at
                ) VALUES (
                    'legacy-evidence-metadata', 'legacy-evidence-user',
                    'legacy-evidence-profile', 'curso-ciencia-computacao',
                    'grade-ciencia-computacao-2023', 'AC_NOVA_01', 'AC',
                    'Legacy evidence', 1, 1, 2025, '2025.1',
                    'UFF', 'CERTIFICADO', 'METADADOS_PREENCHIDOS', NOW(), NOW()
                );
                INSERT INTO sgi_certificate_file_references (
                    file_id, metadata_id, user_id, original_filename,
                    stored_filename, storage_path, extension, size_bytes,
                    mime_type, uploaded_at
                ) VALUES (
                    'legacy-file-01', 'legacy-evidence-metadata',
                    'legacy-evidence-user', 'legacy.pdf', 'legacy-file-01.pdf',
                    '/historical/missing/legacy-file-01.pdf', 'pdf', 128,
                    'application/pdf', NOW()
                )
                """
            )
            connection.commit()

        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                sql.SQL(
                    "SELECT storage_reference, storage_path, "
                    "content_hash_algorithm, content_hash "
                    "FROM {}.sgi_certificate_file_references "
                    "WHERE file_id = 'legacy-file-01'"
                ).format(sql.Identifier(schema))
            ).fetchone()
            constraints = connection.execute(
                """
                SELECT constraint_name
                FROM information_schema.table_constraints
                WHERE table_schema = %s
                  AND table_name = 'sgi_certificate_file_references'
                """,
                (schema,),
            ).fetchall()
            index = connection.execute(
                """
                SELECT indexdef
                FROM pg_indexes
                WHERE schemaname = %s
                  AND indexname =
                      'sgi_certificate_file_references_storage_reference_unique'
                """,
                (schema,),
            ).fetchone()

        self.assertEqual(row["storage_reference"], "legacy_v0_bGVnYWN5LWZpbGUtMDE")
        self.assertEqual(
            row["storage_path"], "/historical/missing/legacy-file-01.pdf"
        )
        self.assertIsNone(row["content_hash_algorithm"])
        self.assertIsNone(row["content_hash"])
        self.assertTrue(
            {
                "sgi_certificate_file_references_storage_reference_check",
                "sgi_certificate_file_references_hash_algorithm_check",
                "sgi_certificate_file_references_hash_check",
                "sgi_certificate_file_references_integrity_pair_check",
                "sgi_certificate_file_references_new_object_check",
            }.issubset({item["constraint_name"] for item in constraints})
        )
        self.assertIsNotNone(index)
        assert index is not None
        self.assertIn("UNIQUE INDEX", index["indexdef"])

    def test_logical_rollback_and_forward_fix_preserve_state_row(self) -> None:
        schema = self._schema("sgi_rollback")
        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            connection.execute(
                sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
            )
            connection.execute(
                """
                INSERT INTO sgi_user_accounts (
                    user_id, name, email, status, active, created_at, updated_at
                ) VALUES (
                    'rollback-preserved-user', 'Rollback Preserved',
                    'rollback-preserved@example.test', 'ACTIVE', TRUE, NOW(), NOW()
                )
                """
            )
            connection.commit()
            history_before = connection.execute(
                sql.SQL(
                    "SELECT installed_rank, version, description, type, checksum, success "
                    "FROM {}.flyway_schema_history ORDER BY installed_rank"
                ).format(sql.Identifier(schema))
            ).fetchall()
            fingerprint_before = fingerprint_digest(
                fingerprint_payload(connection, schema)
            )
            user_before = connection.execute(
                "SELECT user_id, name, email, status, active "
                "FROM sgi_user_accounts WHERE user_id = 'rollback-preserved-user'"
            ).fetchone()

        self._execute_sql_file(
            schema,
            MIGRATIONS / "operations" / "rollback_logical_formal_schema_authority.sql",
        )
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            connection.execute(
                sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
            )
            rolled_back = connection.execute(
                sql.SQL(
                    "SELECT capability_key, phase, active FROM {}.sgi_schema_capabilities"
                ).format(sql.Identifier(schema))
            ).fetchone()
            history_after_rollback = connection.execute(
                sql.SQL(
                    "SELECT installed_rank, version, description, type, checksum, success "
                    "FROM {}.flyway_schema_history ORDER BY installed_rank"
                ).format(sql.Identifier(schema))
            ).fetchall()
            fingerprint_after_rollback = fingerprint_digest(
                fingerprint_payload(connection, schema)
            )
            user_after_rollback = connection.execute(
                "SELECT user_id, name, email, status, active "
                "FROM sgi_user_accounts WHERE user_id = 'rollback-preserved-user'"
            ).fetchone()
        self.assertEqual(rolled_back["phase"], "ROLLED_BACK")
        self.assertFalse(rolled_back["active"])
        self.assertEqual(self._latest_version(schema), EXPECTED_SCHEMA_VERSION)
        self.assertEqual(history_after_rollback, history_before)
        self.assertEqual(fingerprint_after_rollback, fingerprint_before)
        self.assertEqual(user_after_rollback, user_before)

        self._execute_sql_file(
            schema,
            MIGRATIONS / "operations" / "forward_fix_formal_schema_authority.sql",
        )
        assert_schema_current(self.cluster.dsn, schema=schema)
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            forward_fixed = connection.execute(
                sql.SQL(
                    "SELECT capability_key, phase, active "
                    "FROM {}.sgi_schema_capabilities"
                ).format(sql.Identifier(schema))
            ).fetchone()
            history_after_forward_fix = connection.execute(
                sql.SQL(
                    "SELECT installed_rank, version, description, type, checksum, success "
                    "FROM {}.flyway_schema_history ORDER BY installed_rank"
                ).format(sql.Identifier(schema))
            ).fetchall()
        self.assertEqual(forward_fixed["phase"], "ACTIVE")
        self.assertTrue(forward_fixed["active"])
        self.assertEqual(history_after_forward_fix, history_before)

    def test_checksum_mutation_is_reported_by_validate(self) -> None:
        schema = self._schema("sgi_checksum")
        with tempfile.TemporaryDirectory(prefix="sgi_migrations_") as temporary:
            copied = Path(temporary) / "sql"
            shutil.copytree(MIGRATIONS / "sql", copied)
            migrated = run_flyway(
                self.cluster.dsn,
                schema=schema,
                locations=copied,
            )
            self.assertEqual(migrated.exit_code, 0, migrated.stderr)
            migration = copied / "V5__cutover_formal_schema_authority.sql"
            migration.write_text(
                migration.read_text(encoding="utf-8") + "\n-- immutable mutation\n",
                encoding="utf-8",
            )
            validation = run_flyway(
                self.cluster.dsn,
                schema=schema,
                arguments=("validate",),
                locations=copied,
            )
        report = json.loads(validation.stdout)
        self.assertFalse(report["validationSuccessful"])
        self.assertEqual(
            report["invalidMigrations"][0]["errorDetails"]["errorCode"],
            "CHECKSUM_MISMATCH",
        )

    def test_startup_guard_rejects_future_flyway_version(self) -> None:
        schema = self._schema("sgi_future")
        migrated = run_flyway(self.cluster.dsn, schema=schema)
        self.assertEqual(migrated.exit_code, 0, migrated.stderr)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                sql.SQL(
                    "UPDATE {}.flyway_schema_history SET version = %s "
                    "WHERE installed_rank = ("
                    "SELECT MAX(installed_rank) FROM {}.flyway_schema_history)"
                ).format(sql.Identifier(schema), sql.Identifier(schema)),
                (str(int(EXPECTED_SCHEMA_VERSION) + 1),),
            )
            connection.commit()

        with self.assertRaises(SchemaStateError):
            assert_schema_current(self.cluster.dsn, schema=schema)

    def test_concurrent_runners_are_serialized_by_flyway(self) -> None:
        schema = self._schema("sgi_lock")
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _: run_flyway(self.cluster.dsn, schema=schema),
                    range(2),
                )
            )
        self.assertEqual([item.exit_code for item in results], [0, 0])
        with psycopg.connect(self.cluster.dsn) as connection:
            applied = connection.execute(
                sql.SQL(
                    "SELECT COUNT(*) FROM {}.flyway_schema_history "
                    "WHERE version IS NOT NULL AND success = TRUE"
                ).format(sql.Identifier(schema))
            ).fetchone()
        expected_count = len(tuple((MIGRATIONS / "sql").glob("V*__*.sql")))
        self.assertEqual(applied, (expected_count,))
        self.assertEqual(self._latest_version(schema), EXPECTED_SCHEMA_VERSION)


if __name__ == "__main__":
    unittest.main()
