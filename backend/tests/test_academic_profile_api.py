from __future__ import annotations

import unittest
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from fastapi.testclient import TestClient

from backend.app.domain.academic import AcademicProfile, AcademicStatus, DuplicateEnrollmentError
from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.infrastructure.academic_repositories import PostgresAcademicRepository
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import (
    apply_migrations,
    ensure_synthetic_rule_versions,
    reset_reference_seed,
)
from backend.tests.identity_test_support import seed_confirmed_student_identity
from backend.migrations.schema_guard import inspect_schema


class AcademicProfileApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        self.audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        self.academic_repository = PostgresAcademicRepository(self.cluster.dsn)
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.identity_service = LocalIdentityService(
            repository=self.repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
        )

    def _create_account(
        self,
        *,
        profile: UserProfile = UserProfile.ALUNO,
        password: str = "SenhaPerfilAcademico123",
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Usuario {profile.value}",
                email=f"perfil.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(
                AuditActor.system()
                if profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
                else None
            ),
        )
        if profile is UserProfile.ALUNO:
            seed_confirmed_student_identity(self.cluster.dsn, account)
        return account

    def _login_client(self, account, password: str = "SenhaPerfilAcademico123"):
        client = TestClient(self.app)
        client.__enter__()
        response = client.post(
            "/auth/login",
            json={
                "email": account.email,
                "plain_password": password,
            },
        )
        self.assertEqual(response.status_code, 200)
        return client

    def _valid_payload(self, enrollment: str = "202600001") -> dict[str, object]:
        return {
            "course_id": "curso-ciencia-computacao",
            "grade_id": "grade-ciencia-computacao-2023",
            "enrollment": enrollment,
            "current_period": 2,
            "academic_status": "ATIVO",
            "admission_year": 2026,
        }

    def test_courses_endpoint_returns_only_active_grade_options_for_student(self) -> None:
        account = self._create_account()
        self._insert_inactive_grade()

        client = self._login_client(account)
        try:
            response = client.get("/academic/courses")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["course_id"], "curso-ciencia-computacao")
        self.assertEqual(
            {grade["grade_id"] for grade in payload[0]["grades"]},
            {"grade-ciencia-computacao-v0", "grade-ciencia-computacao-2023"},
        )
        self.assertTrue(payload[0]["grades"][0]["active"])
        self.assertNotIn("senha", str(payload).lower())
        self.assertNotIn("password", str(payload).lower())

    def test_courses_endpoint_allows_administrator_to_manage_validator_scope(
        self,
    ) -> None:
        administrator = self._create_account(profile=UserProfile.ADMINISTRADOR)

        client = self._login_client(administrator)
        try:
            response = client.get("/academic/courses")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "curso-ciencia-computacao",
            [course["course_id"] for course in response.json()],
        )

    def test_student_creates_reads_and_updates_own_academic_profile(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            missing_response = client.get("/academic/profile")
            create_response = client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment=" mat-2026-001 "),
            )
            read_response = client.get("/academic/profile")
            update_response = client.put(
                "/academic/profile",
                json={
                    **self._valid_payload(enrollment="MAT-2026-001"),
                    "current_period": 3,
                    "academic_status": "TRANCADO",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(missing_response.status_code, 404)
        self.assertEqual(create_response.status_code, 200)
        created_payload = create_response.json()
        self.assertNotIn("user_id", created_payload)
        self.assertEqual(created_payload["enrollment"], "MAT-2026-001")
        self.assertEqual(created_payload["current_period"], 2)
        self.assertEqual(created_payload["academic_status"], "ATIVO")
        self.assertNotIn("password_hash", created_payload)
        self.assertNotIn("plain_password", created_payload)

        self.assertEqual(read_response.status_code, 200)
        read_payload = read_response.json()
        self.assertEqual(read_payload["profile_id"], created_payload["profile_id"])
        self.assertNotIn("user_id", read_payload)
        self.assertEqual(update_response.status_code, 200)
        update_payload = update_response.json()
        self.assertEqual(update_payload["profile_id"], created_payload["profile_id"])
        self.assertEqual(update_payload["current_period"], 3)
        self.assertEqual(update_payload["academic_status"], "TRANCADO")
        self.assertNotIn("user_id", update_payload)

        fresh_repository = PostgresAcademicRepository(self.cluster.dsn)
        persisted = fresh_repository.get_academic_profile_by_user_id(account.user_id)
        self.assertIsNotNone(persisted)
        assert persisted is not None
        self.assertEqual(persisted.enrollment, "MAT-2026-001")
        self.assertEqual(persisted.current_period, 3)

    def test_curricular_context_returns_grade_requirements_without_user_id(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            create_response = client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment="202600010"),
            )
            context_response = client.get("/academic/curricular-context")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(context_response.status_code, 200)
        payload = context_response.json()
        self.assertEqual(payload["status"], "SEM_PROGRESSO")
        self.assertEqual(payload["course_id"], "curso-ciencia-computacao")
        self.assertEqual(payload["grade_id"], "grade-ciencia-computacao-2023")
        self.assertTrue(payload["requires_ac"])
        self.assertEqual(payload["ac_required_hours"], 32)
        self.assertEqual(payload["ac_computed_hours"], 0)
        self.assertEqual(payload["ac_missing_hours"], 32)
        self.assertEqual({item["nature"] for item in payload["progress"]}, {"AC"})
        self.assertNotIn("requires_acex", payload)
        self.assertNotIn("user_id", payload)
        self.assertNotIn("password", str(payload).lower())

    def test_curricular_context_without_profile_returns_controlled_state(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            response = client.get("/academic/curricular-context")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "SEM_PERFIL_ACADEMICO")
        self.assertIsNone(payload["course_id"])
        self.assertFalse(payload["requires_ac"])
        self.assertEqual(payload["progress"], [])

    def test_curricular_context_without_rules_returns_controlled_state(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            self._remove_default_curricular_requirements()
            create_response = client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment="202600011"),
            )
            context_response = client.get("/academic/curricular-context")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(context_response.status_code, 200)
        payload = context_response.json()
        self.assertEqual(payload["status"], "SEM_REGRA_CURRICULAR")
        self.assertEqual(payload["course_id"], "curso-ciencia-computacao")
        self.assertEqual(payload["grade_id"], "grade-ciencia-computacao-2023")
        self.assertEqual(payload["ac_required_hours"], 0)
        self.assertEqual(payload["progress"], [])

    def test_student_dashboard_returns_requirements_and_declared_hours_only(
        self,
    ) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment="202600012"),
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json={
                    "activity_title": "Semana Acadêmica de Computação",
                    "category_id": "AC_NOVA_03",
                    "category_nature": "AC",
                    "subtype": None,
                    "declared_hours": 12,
                    "realization_month": 4,
                    "realization_year": 2026,
                    "reference_semester": "2026.1",
                    "responsible_institution": "Instituto de Computação",
                    "proof_type": "Certificado digital",
                    "project_condition": "SEM_PROJETO",
                    "scholarship_condition": "SEM_BOLSA",
                },
            )
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                    "If-Match": metadata_response.headers["etag"],
                    "Idempotency-Key": f"dashboard-declared-{uuid4().hex}",
                },
            )
            self.assertEqual(upload_response.status_code, 201, upload_response.text)
            submit_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": upload_response.headers["etag"]},
            )
            self.assertEqual(submit_response.status_code, 200, submit_response.text)
            dashboard_response = client.get("/academic/student-dashboard")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(metadata_response.status_code, 200)
        self.assertEqual(dashboard_response.status_code, 200)
        payload = dashboard_response.json()
        self.assertEqual(payload["status"], "SEM_PROGRESSO")
        self.assertEqual(payload["course_id"], "curso-ciencia-computacao")
        self.assertEqual(payload["grade_id"], "grade-ciencia-computacao-2023")
        self.assertTrue(payload["requires_ac"])
        ac_total = next(item for item in payload["totals"] if item["nature"] == "AC")
        self.assertEqual({item["nature"] for item in payload["totals"]}, {"AC"})
        self.assertEqual(ac_total["required_hours"], 32)
        self.assertEqual(ac_total["declared_hours"], 12)
        self.assertEqual(ac_total["approved_hours"], 0)
        self.assertEqual(ac_total["awaiting_confirmation_hours"], 0)
        self.assertEqual(ac_total["confirmed_hours"], 0)
        self.assertEqual(ac_total["refused_hours"], 0)
        self.assertEqual(ac_total["missing_hours"], 32)
        self.assertEqual(
            [(item["key"], item["hours"]) for item in ac_total["breakdown"]],
            [
                ("declared", 12),
                ("approved", 0),
                ("awaiting_confirmation", 0),
                ("confirmed", 0),
                ("refused", 0),
            ],
        )
        self.assertIn("Declaradas", [item["label"] for item in ac_total["breakdown"]])
        self.assertNotIn("requires_acex", payload)
        serialized = str(payload).lower()
        self.assertNotIn("user_id", serialized)
        self.assertNotIn("profile_id", serialized)
        self.assertNotIn("metadata_id", serialized)
        self.assertNotIn("file_id", serialized)
        self.assertNotIn("storage_path", serialized)

    def test_student_dashboard_counts_partially_validated_confirmed_hours_via_http(
        self,
    ) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment="202600013"),
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json={
                    "activity_title": "Oficina de Programação Segura",
                    "category_id": "AC_NOVA_03",
                    "category_nature": "AC",
                    "subtype": None,
                    "declared_hours": 20,
                    "realization_month": 5,
                    "realization_year": 2026,
                    "reference_semester": "2026.1",
                    "responsible_institution": "Instituto de Computação",
                    "proof_type": "Certificado digital",
                    "project_condition": "SEM_PROJETO",
                    "scholarship_condition": "SEM_BOLSA",
                },
            )
            metadata_id = metadata_response.json()["metadata_id"]
            file_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-parcial.pdf",
                    "If-Match": metadata_response.headers["etag"],
                    "Idempotency-Key": f"dashboard-partial-{uuid4().hex}",
                },
            )
            self.assertEqual(file_response.status_code, 201, file_response.text)
            submit_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": file_response.headers["etag"]},
            )
            self.assertEqual(submit_response.status_code, 200, submit_response.text)
            certificate_id = submit_response.json()["certificate_id"]
            self._mark_certificate_as_partially_validated_and_confirmed(
                certificate_id=certificate_id,
                user_id=account.user_id,
                homologated_hours=7,
            )
            dashboard_response = client.get("/academic/student-dashboard")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(metadata_response.status_code, 200)
        self.assertEqual(file_response.status_code, 201)
        self.assertEqual(submit_response.status_code, 200)
        self.assertEqual(dashboard_response.status_code, 200)
        payload = dashboard_response.json()
        ac_total = next(item for item in payload["totals"] if item["nature"] == "AC")
        self.assertEqual(ac_total["declared_hours"], 20)
        self.assertEqual(ac_total["approved_hours"], 7)
        self.assertEqual(ac_total["awaiting_confirmation_hours"], 0)
        self.assertEqual(ac_total["confirmed_hours"], 7)
        self.assertEqual(ac_total["refused_hours"], 0)
        self.assertEqual(ac_total["missing_hours"], 25)
        self.assertEqual(
            [(item["key"], item["hours"]) for item in ac_total["breakdown"]],
            [
                ("declared", 20),
                ("approved", 7),
                ("awaiting_confirmation", 0),
                ("confirmed", 7),
                ("refused", 0),
            ],
        )

    def test_partial_legacy_schema_is_refused_without_repair(self) -> None:
        schema_name = f"onda31_{uuid4().hex}"
        try:
            with psycopg.connect(self.cluster.dsn, autocommit=True) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
                    )
                    cursor.execute(
                        sql.SQL(
                            "CREATE TABLE {}.sgi_courses (course_id TEXT PRIMARY KEY)"
                        ).format(sql.Identifier(schema_name))
                    )

            preflight = inspect_schema(self.cluster.dsn, schema=schema_name)

            self.assertEqual(preflight.state, "PARTIAL")
            self.assertEqual(preflight.action, "REFUSE_WITHOUT_MUTATION")
            self.assertEqual(preflight.application_table_count, 1)
            with psycopg.connect(self.cluster.dsn) as connection:
                table_count = connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM information_schema.tables
                    WHERE table_schema = %s
                    """,
                    (schema_name,),
                ).fetchone()
                history = connection.execute(
                    "SELECT to_regclass(%s)",
                    (f"{schema_name}.flyway_schema_history",),
                ).fetchone()
            self.assertEqual(table_count, (1,))
            self.assertEqual(history, (None,))
        finally:
            with psycopg.connect(self.cluster.dsn, autocommit=True) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("DROP SCHEMA {} CASCADE").format(
                            sql.Identifier(schema_name)
                        )
                    )

    def test_database_enforces_category_subcategory_and_rule_context_integrity(
        self,
    ) -> None:
        suffix = uuid4().hex
        other_course_id = f"curso-integridade-{suffix}"
        cross_course_category_id = f"CROSS_{suffix}"
        first_category_id = f"CAT_A_{suffix}"
        second_category_id = f"CAT_B_{suffix}"
        subcategory_id = f"SUB_{suffix}"
        attempted_rule_ids = [
            f"rule-cross-{suffix}",
            f"rule-subcategory-{suffix}",
            f"rule-nature-{suffix}",
            f"rule-duplicate-{suffix}",
        ]
        rule_insert = """
            INSERT INTO sgi_curricular_rules (
                rule_id,
                course_id,
                grade_id,
                nature,
                category_id,
                subtype,
                admission_year_start,
                admission_year_end,
                limit_type,
                limit_hours,
                limit_unit,
                requires_formal_proof,
                allows_unlisted,
                active,
                created_at,
                updated_at
            ) VALUES (
                %(rule_id)s,
                'curso-ciencia-computacao',
                'grade-ciencia-computacao-2023',
                %(nature)s,
                %(category_id)s,
                %(subtype)s,
                2023,
                NULL,
                %(limit_type)s,
                1,
                'HOURS',
                TRUE,
                FALSE,
                TRUE,
                NOW(),
                NOW()
            )
        """

        with psycopg.connect(self.cluster.dsn) as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO sgi_courses (
                            course_id, name, code, active, created_at, updated_at
                        ) VALUES (%s, %s, %s, TRUE, NOW(), NOW())
                        """,
                        (other_course_id, "Curso de integridade", f"INT-{suffix}"),
                    )
                    cursor.executemany(
                        """
                        INSERT INTO sgi_activity_categories (
                            course_id,
                            category_id,
                            name,
                            nature,
                            description,
                            active,
                            requires_manual_review,
                            created_at,
                            updated_at
                        ) VALUES (%s, %s, %s, 'AC', NULL, TRUE, FALSE, NOW(), NOW())
                        """,
                        [
                            (
                                other_course_id,
                                cross_course_category_id,
                                f"Categoria externa {suffix}",
                            ),
                            (
                                "curso-ciencia-computacao",
                                first_category_id,
                                f"Categoria A {suffix}",
                            ),
                            (
                                "curso-ciencia-computacao",
                                second_category_id,
                                f"Categoria B {suffix}",
                            ),
                        ],
                    )
                    cursor.execute(
                        """
                        INSERT INTO sgi_activity_subcategories (
                            course_id,
                            category_id,
                            subcategory_id,
                            name,
                            description,
                            active,
                            created_at,
                            updated_at
                        ) VALUES (
                            'curso-ciencia-computacao',
                            %s,
                            %s,
                            %s,
                            NULL,
                            TRUE,
                            NOW(),
                            NOW()
                        )
                        """,
                        (first_category_id, subcategory_id, f"Subcategoria {suffix}"),
                    )
                connection.commit()

                rejected_cases = (
                    (
                        psycopg.errors.ForeignKeyViolation,
                        {
                            "rule_id": attempted_rule_ids[0],
                            "nature": "AC",
                            "category_id": cross_course_category_id,
                            "subtype": None,
                            "limit_type": "OCCURRENCE",
                        },
                    ),
                    (
                        psycopg.errors.ForeignKeyViolation,
                        {
                            "rule_id": attempted_rule_ids[1],
                            "nature": "AC",
                            "category_id": second_category_id,
                            "subtype": subcategory_id,
                            "limit_type": "OCCURRENCE",
                        },
                    ),
                    (
                        psycopg.errors.ForeignKeyViolation,
                        {
                            "rule_id": attempted_rule_ids[2],
                            "nature": "ACEX",
                            "category_id": first_category_id,
                            "subtype": None,
                            "limit_type": "OCCURRENCE",
                        },
                    ),
                    (
                        psycopg.errors.UniqueViolation,
                        {
                            "rule_id": attempted_rule_ids[3],
                            "nature": "AC",
                            "category_id": "AC_NOVA_01",
                            "subtype": None,
                            "limit_type": "SEMESTER",
                        },
                    ),
                )
                for expected_error, params in rejected_cases:
                    with self.subTest(expected_error=expected_error.__name__):
                        with self.assertRaises(expected_error):
                            with connection.transaction():
                                with connection.cursor() as cursor:
                                    cursor.execute(rule_insert, params)
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM sgi_curricular_rules WHERE rule_id = ANY(%s)",
                        (attempted_rule_ids,),
                    )
                    cursor.execute(
                        """
                        DELETE FROM sgi_activity_subcategories
                        WHERE course_id = 'curso-ciencia-computacao'
                          AND category_id = %s
                        """,
                        (first_category_id,),
                    )
                    cursor.execute(
                        """
                        DELETE FROM sgi_activity_categories
                        WHERE (course_id = 'curso-ciencia-computacao'
                               AND category_id IN (%s, %s))
                           OR (course_id = %s AND category_id = %s)
                        """,
                        (
                            first_category_id,
                            second_category_id,
                            other_course_id,
                            cross_course_category_id,
                        ),
                    )
                    cursor.execute(
                        "DELETE FROM sgi_courses WHERE course_id = %s",
                        (other_course_id,),
                    )
                connection.commit()

    def test_inactive_categories_subcategories_and_rules_do_not_govern_new_calculation(
        self,
    ) -> None:
        suffix = uuid4().hex
        active_category_id = f"ACTIVE_{suffix}"
        inactive_category_id = f"INACTIVE_{suffix}"
        active_subcategory_id = f"ACTIVE_SUB_{suffix}"
        inactive_subcategory_id = f"INACTIVE_SUB_{suffix}"
        rule_ids = {
            "active-generic": f"rule-active-generic-{suffix}",
            "active-subcategory": f"rule-active-subcategory-{suffix}",
            "inactive-subcategory": f"rule-inactive-subcategory-{suffix}",
            "inactive-category": f"rule-inactive-category-{suffix}",
            "inactive-rule": f"rule-inactive-{suffix}",
        }

        with psycopg.connect(self.cluster.dsn) as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.executemany(
                        """
                        INSERT INTO sgi_activity_categories (
                            course_id,
                            category_id,
                            name,
                            nature,
                            description,
                            active,
                            requires_manual_review,
                            created_at,
                            updated_at
                        ) VALUES (
                            'curso-ciencia-computacao',
                            %s,
                            %s,
                            'AC',
                            NULL,
                            %s,
                            FALSE,
                            NOW(),
                            NOW()
                        )
                        """,
                        [
                            (active_category_id, f"Ativa {suffix}", True),
                            (inactive_category_id, f"Inativa {suffix}", False),
                        ],
                    )
                    cursor.executemany(
                        """
                        INSERT INTO sgi_activity_subcategories (
                            course_id,
                            category_id,
                            subcategory_id,
                            name,
                            description,
                            active,
                            created_at,
                            updated_at
                        ) VALUES (
                            'curso-ciencia-computacao',
                            %s,
                            %s,
                            %s,
                            NULL,
                            %s,
                            NOW(),
                            NOW()
                        )
                        """,
                        [
                            (
                                active_category_id,
                                active_subcategory_id,
                                f"Subcategoria ativa {suffix}",
                                True,
                            ),
                            (
                                active_category_id,
                                inactive_subcategory_id,
                                f"Subcategoria inativa {suffix}",
                                False,
                            ),
                        ],
                    )
                    cursor.executemany(
                        """
                        INSERT INTO sgi_curricular_rules (
                            rule_id,
                            course_id,
                            grade_id,
                            nature,
                            category_id,
                            subtype,
                            admission_year_start,
                            admission_year_end,
                            limit_type,
                            limit_hours,
                            limit_unit,
                            requires_formal_proof,
                            allows_unlisted,
                            active,
                            created_at,
                            updated_at
                        ) VALUES (
                            %s,
                            'curso-ciencia-computacao',
                            'grade-ciencia-computacao-v0',
                            'AC',
                            %s,
                            %s,
                            NULL,
                            NULL,
                            %s,
                            5,
                            'HOURS',
                            TRUE,
                            FALSE,
                            %s,
                            NOW(),
                            NOW()
                        )
                        """,
                        [
                            (
                                rule_ids["active-generic"],
                                active_category_id,
                                None,
                                "OCCURRENCE",
                                True,
                            ),
                            (
                                rule_ids["active-subcategory"],
                                active_category_id,
                                active_subcategory_id,
                                "OCCURRENCE",
                                True,
                            ),
                            (
                                rule_ids["inactive-subcategory"],
                                active_category_id,
                                inactive_subcategory_id,
                                "OCCURRENCE",
                                True,
                            ),
                            (
                                rule_ids["inactive-category"],
                                inactive_category_id,
                                None,
                                "OCCURRENCE",
                                True,
                            ),
                            (
                                rule_ids["inactive-rule"],
                                active_category_id,
                                None,
                                "SEMESTER",
                                False,
                            ),
                        ],
                    )
                connection.commit()

                categories = self.academic_repository.list_active_activity_categories(
                    "curso-ciencia-computacao"
                )
                category = next(
                    item for item in categories if item.category_id == active_category_id
                )
                rules = self.academic_repository.list_active_curricular_rules(
                    "grade-ciencia-computacao-v0",
                    2026,
                )

                self.assertNotIn(
                    inactive_category_id,
                    {item.category_id for item in categories},
                )
                self.assertEqual(
                    {item.subcategory_id for item in category.subcategories},
                    {active_subcategory_id},
                )
                self.assertEqual(
                    {rule.rule_id for rule in rules if rule.rule_id in rule_ids.values()},
                    {
                        rule_ids["active-generic"],
                        rule_ids["active-subcategory"],
                    },
                )
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM sgi_curricular_rules WHERE rule_id = ANY(%s)",
                        (list(rule_ids.values()),),
                    )
                    cursor.execute(
                        """
                        DELETE FROM sgi_activity_subcategories
                        WHERE course_id = 'curso-ciencia-computacao'
                          AND category_id = %s
                        """,
                        (active_category_id,),
                    )
                    cursor.execute(
                        """
                        DELETE FROM sgi_activity_categories
                        WHERE course_id = 'curso-ciencia-computacao'
                          AND category_id IN (%s, %s)
                        """,
                        (active_category_id, inactive_category_id),
                    )
                connection.commit()

    def test_curricular_rules_seed_is_read_with_category_dimension(self) -> None:
        reset_reference_seed(self.cluster.dsn)
        rules = self.academic_repository.list_active_curricular_rules(
            "grade-ciencia-computacao-v0",
            2022,
        )
        categories = self.academic_repository.list_active_activity_categories(
            "curso-ciencia-computacao"
        )

        self.assertEqual(len(rules), 21)
        self.assertEqual({rule.course_id for rule in rules}, {"curso-ciencia-computacao"})
        self.assertEqual({rule.nature.value for rule in rules}, {"AC"})
        self.assertTrue(
            all(rule.category_id.startswith("AC_ANTIGA_") for rule in rules)
        )
        self.assertEqual(
            {rule.limit_type.value for rule in rules},
            {"EQUIVALENCE", "SEMESTER"},
        )
        self.assertEqual(
            {rule.limit_unit.value for rule in rules}, {"HOURS", "UNIT"}
        )
        self.assertTrue(all(rule.requires_formal_proof for rule in rules))
        self.assertEqual(sum(rule.allows_unlisted for rule in rules), 1)
        self.assertEqual(len(categories), 36)
        self.assertEqual({category.nature.value for category in categories}, {"AC"})
        self.assertEqual(sum(category.requires_manual_review for category in categories), 2)
        self.assertTrue(
            all(
                category.category_id.startswith(("AC_ANTIGA_", "AC_NOVA_"))
                for category in categories
            )
        )

    def test_student_dashboard_preserves_submitted_rule_snapshot_via_http(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment="202600014"),
            )
            first_metadata = client.post(
                "/academic/certificate-metadata",
                json={
                    "activity_title": "Projeto de Pesquisa",
                    "category_id": "AC_NOVA_07",
                    "category_nature": "AC",
                    "subtype": None,
                    "declared_hours": 20,
                    "realization_month": 5,
                    "realization_year": 2026,
                    "reference_semester": "2026.1",
                    "responsible_institution": "Instituto de Computação",
                    "proof_type": "Certificado digital",
                    "project_condition": "SEM_PROJETO",
                    "scholarship_condition": "SEM_BOLSA",
                },
            )
            first_metadata_id = first_metadata.json()["metadata_id"]
            first_upload = client.post(
                f"/academic/certificate-metadata/{first_metadata_id}/file",
                content=b"%PDF-1.4\npesquisa",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "pesquisa.pdf",
                    "If-Match": first_metadata.headers["etag"],
                    "Idempotency-Key": f"dashboard-snapshot-first-{uuid4().hex}",
                },
            )
            self.assertEqual(first_upload.status_code, 201, first_upload.text)
            first_submit = client.post(
                f"/academic/certificate-metadata/{first_metadata_id}/submit",
                headers={"If-Match": first_upload.headers["etag"]},
            )
            self.assertEqual(first_submit.status_code, 200, first_submit.text)

            second_metadata = client.post(
                "/academic/certificate-metadata",
                json={
                    "activity_title": "Monitoria de Ensino",
                    "category_id": "AC_NOVA_06",
                    "category_nature": "AC",
                    "subtype": None,
                    "declared_hours": 20,
                    "realization_month": 6,
                    "realization_year": 2026,
                    "reference_semester": "2026.1",
                    "responsible_institution": "Instituto de Computação",
                    "proof_type": "Certificado digital",
                    "project_condition": "SEM_PROJETO",
                    "scholarship_condition": "SEM_BOLSA",
                },
            )
            second_metadata_id = second_metadata.json()["metadata_id"]
            second_upload = client.post(
                f"/academic/certificate-metadata/{second_metadata_id}/file",
                content=b"%PDF-1.4\nensino",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "ensino.pdf",
                    "If-Match": second_metadata.headers["etag"],
                    "Idempotency-Key": f"dashboard-snapshot-second-{uuid4().hex}",
                },
            )
            self.assertEqual(second_upload.status_code, 201, second_upload.text)
            second_submit = client.post(
                f"/academic/certificate-metadata/{second_metadata_id}/submit",
                headers={"If-Match": second_upload.headers["etag"]},
            )
            self.assertEqual(second_submit.status_code, 200, second_submit.text)

            self._insert_category_rule_set(
                category_id="PESQUISA_HTTP",
                total_limit=10,
            )
            self._insert_category_rule_set(
                category_id="ENSINO_HTTP",
                total_limit=6,
            )
            self._set_metadata_category(first_metadata_id, "PESQUISA_HTTP")
            self._set_metadata_category(second_metadata_id, "ENSINO_HTTP")
            self._mark_certificate_as_validated(
                certificate_id=first_submit.json()["certificate_id"],
                user_id=account.user_id,
                homologated_hours=20,
            )
            self._mark_certificate_as_validated(
                certificate_id=second_submit.json()["certificate_id"],
                user_id=account.user_id,
                homologated_hours=20,
            )
            dashboard_response = client.get("/academic/student-dashboard")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(first_metadata.status_code, 200)
        self.assertEqual(first_submit.status_code, 200)
        self.assertEqual(second_metadata.status_code, 200)
        self.assertEqual(second_submit.status_code, 200)
        self.assertEqual(dashboard_response.status_code, 200)
        ac_total = next(
            item for item in dashboard_response.json()["totals"] if item["nature"] == "AC"
        )
        self.assertEqual(ac_total["declared_hours"], 40)
        self.assertEqual(ac_total["approved_hours"], 32)
        self.assertEqual(ac_total["confirmed_hours"], 0)

    def test_student_dashboard_keeps_manual_review_without_optimistic_count_via_http(
        self,
    ) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._valid_payload(
                    enrollment=f"MANUAL-{uuid4().hex[:16]}"
                ),
            )
            options_response = client.get("/academic/certificate-metadata/options")
            manual_option = next(
                category
                for category in options_response.json()["categories"]
                if category["category_id"] == "AC_NOVA_NAO_PREVISTA"
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json={
                    "activity_title": "Atividade não prevista",
                    "category_id": "AC_NOVA_NAO_PREVISTA",
                    "category_nature": "AC",
                    "subtype": None,
                    "declared_hours": 20,
                    "realization_month": 5,
                    "realization_year": 2026,
                    "reference_semester": "2026.1",
                    "responsible_institution": "Instituto de Computação",
                    "proof_type": "Certificado digital",
                    "project_condition": "SEM_PROJETO",
                    "scholarship_condition": "SEM_BOLSA",
                },
            )
            self.assertEqual(metadata_response.status_code, 200)
            self.assertIsNone(metadata_response.json()["potential_hours"])
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\natividade-nao-prevista",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "atividade-nao-prevista.pdf",
                    "If-Match": metadata_response.headers["etag"],
                    "Idempotency-Key": f"dashboard-manual-{uuid4().hex}",
                },
            )
            self.assertEqual(upload_response.status_code, 201, upload_response.text)
            submit_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": upload_response.headers["etag"]},
            )
            self.assertEqual(submit_response.status_code, 200)
            self._mark_certificate_as_validated(
                certificate_id=submit_response.json()["certificate_id"],
                user_id=account.user_id,
                homologated_hours=20,
            )
            dashboard_response = client.get("/academic/student-dashboard")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(options_response.status_code, 200)
        self.assertFalse(manual_option["requires_subtype"])
        self.assertEqual(upload_response.status_code, 201)
        self.assertEqual(dashboard_response.status_code, 200)
        ac_total = next(
            item for item in dashboard_response.json()["totals"] if item["nature"] == "AC"
        )
        self.assertEqual(ac_total["declared_hours"], 20)
        self.assertEqual(ac_total["approved_hours"], 20)
        self.assertEqual(ac_total["confirmed_hours"], 0)

    def test_student_dashboard_preserves_optional_subtype_precedence_via_http(
        self,
    ) -> None:
        suffix = uuid4().hex
        category_id = f"PESQUISA_SUBTIPO_{suffix}"
        subtype = f"CURSO_{suffix}"
        self._insert_subtype_rule_set(category_id=category_id, subtype=subtype)
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._valid_payload(
                    enrollment=f"SUBTYPE-{suffix[:16]}"
                ),
            )
            options_response = client.get("/academic/certificate-metadata/options")
            category_option = next(
                category
                for category in options_response.json()["categories"]
                if category["category_id"] == category_id
            )
            specific_metadata = client.post(
                "/academic/certificate-metadata",
                json={
                    "activity_title": "Curso de pesquisa",
                    "category_id": category_id,
                    "category_nature": "AC",
                    "subtype": subtype,
                    "declared_hours": 12,
                    "realization_month": 5,
                    "realization_year": 2026,
                    "reference_semester": "2026.1",
                    "responsible_institution": "Instituto de Computação",
                    "proof_type": "Certificado digital",
                    "project_condition": "SEM_PROJETO",
                    "scholarship_condition": "SEM_BOLSA",
                },
            )
            generic_metadata = client.post(
                "/academic/certificate-metadata",
                json={
                    "activity_title": "Projeto de pesquisa",
                    "category_id": category_id,
                    "category_nature": "AC",
                    "subtype": None,
                    "declared_hours": 12,
                    "realization_month": 6,
                    "realization_year": 2026,
                    "reference_semester": "2026.1",
                    "responsible_institution": "Instituto de Computação",
                    "proof_type": "Certificado digital",
                    "project_condition": "SEM_PROJETO",
                    "scholarship_condition": "SEM_BOLSA",
                },
            )
            self.assertEqual(specific_metadata.status_code, 200)
            self.assertEqual(generic_metadata.status_code, 200)

            submissions = []
            for metadata_response, filename in (
                (specific_metadata, "curso-pesquisa.pdf"),
                (generic_metadata, "projeto-pesquisa.pdf"),
            ):
                metadata_id = metadata_response.json()["metadata_id"]
                upload_response = client.post(
                    f"/academic/certificate-metadata/{metadata_id}/file",
                    content=b"%PDF-1.4\npesquisa",
                    headers={
                        "Content-Type": "application/pdf",
                        "X-SGI-Filename": filename,
                        "If-Match": metadata_response.headers["etag"],
                        "Idempotency-Key": f"dashboard-subtype-{uuid4().hex}",
                    },
                )
                self.assertEqual(upload_response.status_code, 201)
                submit_response = client.post(
                    f"/academic/certificate-metadata/{metadata_id}/submit",
                    headers={"If-Match": upload_response.headers["etag"]},
                )
                self.assertEqual(submit_response.status_code, 200)
                submissions.append(submit_response.json()["certificate_id"])

            for certificate_id in submissions:
                self._mark_certificate_as_validated(
                    certificate_id=certificate_id,
                    user_id=account.user_id,
                    homologated_hours=12,
                )
            dashboard_response = client.get("/academic/student-dashboard")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(options_response.status_code, 200)
        self.assertFalse(category_option["requires_subtype"])
        self.assertEqual(category_option["subtypes"], [subtype])
        self.assertEqual(dashboard_response.status_code, 200)
        ac_total = next(
            item for item in dashboard_response.json()["totals"] if item["nature"] == "AC"
        )
        self.assertEqual(ac_total["declared_hours"], 24)
        self.assertEqual(ac_total["approved_hours"], 14)
        self.assertEqual(ac_total["confirmed_hours"], 0)

    def test_student_dashboard_rejects_missing_authentication_and_non_student(
        self,
    ) -> None:
        with TestClient(self.app) as client:
            unauthenticated_response = client.get("/academic/student-dashboard")

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        validator_client = self._login_client(validator)
        try:
            validator_response = validator_client.get("/academic/student-dashboard")
        finally:
            validator_client.__exit__(None, None, None)

        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(validator_response.status_code, 403)

    def test_route_rejects_missing_authentication(self) -> None:
        with TestClient(self.app) as client:
            response = client.get("/academic/profile")
            context_response = client.get("/academic/curricular-context")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(context_response.status_code, 401)

    def test_route_rejects_user_id_in_payload(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            response = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "user_id": "outro-usuario"},
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 422)

    def test_route_rejects_duplicate_enrollment(self) -> None:
        first_account = self._create_account()
        second_account = self._create_account()

        first_client = self._login_client(first_account)
        try:
            first_response = first_client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment="202600002"),
            )
        finally:
            first_client.__exit__(None, None, None)

        second_client = self._login_client(second_account)
        try:
            duplicate_response = second_client.put(
                "/academic/profile",
                json=self._valid_payload(enrollment="202600002"),
            )
        finally:
            second_client.__exit__(None, None, None)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(duplicate_response.status_code, 409)
        self.assertIn("Matrícula", duplicate_response.json()["detail"])

    def test_persistent_layer_rejects_duplicate_enrollment_without_api_prevalidation(
        self,
    ) -> None:
        first_account = self._create_account()
        second_account = self._create_account()
        now = datetime.now(UTC)

        self.academic_repository.save_academic_profile(
            AcademicProfile(
                profile_id=str(uuid4()),
                user_id=first_account.user_id,
                course_id="curso-ciencia-computacao",
                grade_id="grade-ciencia-computacao-v0",
                enrollment="MAT-UNICA-001",
                current_period=2,
                academic_status=AcademicStatus.ATIVO,
                admission_year=2026,
                created_at=now,
                updated_at=now,
            )
        )

        with self.assertRaises(DuplicateEnrollmentError):
            self.academic_repository.save_academic_profile(
                AcademicProfile(
                    profile_id=str(uuid4()),
                    user_id=second_account.user_id,
                    course_id="curso-ciencia-computacao",
                    grade_id="grade-ciencia-computacao-v0",
                    enrollment="mat-unica-001",
                    current_period=2,
                    academic_status=AcademicStatus.ATIVO,
                    admission_year=2026,
                    created_at=now,
                    updated_at=now,
                )
            )

    def test_route_rejects_invalid_course_grade_and_status_inputs(self) -> None:
        account = self._create_account()
        self._insert_other_course_and_grade()
        self._insert_inactive_grade()

        client = self._login_client(account)
        try:
            unknown_course = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "course_id": "curso-inexistente"},
            )
            unknown_grade = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "grade_id": "grade-inexistente"},
            )
            inactive_grade = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "grade_id": "grade-inativa-teste"},
            )
            incompatible_grade = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "grade_id": "grade-outro-curso"},
            )
            invalid_year = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "admission_year": 1949},
            )
            invalid_period = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "current_period": 0},
            )
            invalid_status = client.put(
                "/academic/profile",
                json={**self._valid_payload(), "academic_status": "INVENTADO"},
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(unknown_course.status_code, 400)
        self.assertEqual(unknown_grade.status_code, 400)
        self.assertEqual(inactive_grade.status_code, 400)
        self.assertEqual(incompatible_grade.status_code, 400)
        self.assertEqual(invalid_year.status_code, 422)
        self.assertEqual(invalid_period.status_code, 422)
        self.assertEqual(invalid_status.status_code, 422)

    def test_non_student_profile_cannot_use_student_academic_profile_api(self) -> None:
        account = self._create_account(profile=UserProfile.VALIDADOR)

        client = self._login_client(account)
        try:
            courses_response = client.get("/academic/courses")
            profile_response = client.get("/academic/profile")
            context_response = client.get("/academic/curricular-context")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(courses_response.status_code, 403)
        self.assertEqual(profile_response.status_code, 403)
        self.assertEqual(context_response.status_code, 403)

    def _insert_inactive_grade(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_curriculum_grades (
                        grade_id,
                        course_id,
                        name,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (
                        'grade-inativa-teste',
                        'curso-ciencia-computacao',
                        'Grade inativa teste',
                        FALSE,
                        NOW(),
                        NOW()
                    )
                    ON CONFLICT (grade_id) DO NOTHING
                    """
                )
            connection.commit()

    def _insert_other_course_and_grade(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_courses (
                        course_id,
                        name,
                        code,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (
                        'curso-outro-teste',
                        'Outro Curso Teste',
                        'OUTRO',
                        TRUE,
                        NOW(),
                        NOW()
                    )
                    ON CONFLICT (course_id) DO NOTHING
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_curriculum_grades (
                        grade_id,
                        course_id,
                        name,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (
                        'grade-outro-curso',
                        'curso-outro-teste',
                        'Grade de outro curso',
                        TRUE,
                        NOW(),
                        NOW()
                    )
                    ON CONFLICT (grade_id) DO NOTHING
                    """
                )
            connection.commit()

    def _remove_default_curricular_requirements(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    DELETE FROM sgi_curricular_requirements
                    WHERE grade_id = 'grade-ciencia-computacao-2023'
                    """
                )
            connection.commit()

    def _mark_certificate_as_partially_validated_and_confirmed(
        self,
        *,
        certificate_id: str,
        user_id: str,
        homologated_hours: int,
    ) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_submitted_certificates
                    SET
                        docente_status = 'VALIDADO_PARCIAL',
                        institutional_status = 'CONFIRMADO_ACADEMICAMENTE',
                        homologated_hours = %(homologated_hours)s
                    WHERE certificate_id = %(certificate_id)s
                      AND user_id = %(user_id)s
                    """,
                    {
                        "certificate_id": certificate_id,
                        "user_id": user_id,
                        "homologated_hours": homologated_hours,
                    },
                )
                updated_rows = cursor.rowcount
            connection.commit()

        self.assertEqual(updated_rows, 1)

    def _mark_certificate_as_validated(
        self,
        *,
        certificate_id: str,
        user_id: str,
        homologated_hours: int,
    ) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_submitted_certificates
                    SET
                        docente_status = 'VALIDADO',
                        homologated_hours = %(homologated_hours)s
                    WHERE certificate_id = %(certificate_id)s
                      AND user_id = %(user_id)s
                    """,
                    {
                        "certificate_id": certificate_id,
                        "user_id": user_id,
                        "homologated_hours": homologated_hours,
                    },
                )
                updated_rows = cursor.rowcount
            connection.commit()

        self.assertEqual(updated_rows, 1)

    def _set_metadata_category(self, metadata_id: str, category_id: str) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_certificate_metadata_drafts
                    SET category_id = %(category_id)s
                    WHERE metadata_id = %(metadata_id)s
                    """,
                    {"metadata_id": metadata_id, "category_id": category_id},
                )
                updated_rows = cursor.rowcount
                cursor.execute(
                    """
                    UPDATE sgi_submitted_certificates
                    SET snapshot_category_id = %(category_id)s
                    WHERE metadata_id = %(metadata_id)s
                    """,
                    {"metadata_id": metadata_id, "category_id": category_id},
                )
                updated_submissions = cursor.rowcount
            connection.commit()

        self.assertEqual(updated_rows, 1)
        self.assertEqual(updated_submissions, 1)

    def _insert_subtype_rule_set(self, *, category_id: str, subtype: str) -> None:
        rule_rows = [
            ("generic-occurrence", None, "OCCURRENCE", 10),
            ("generic-semester", None, "SEMESTER", 30),
            ("generic-total", None, "TOTAL_CATEGORY", 30),
            ("specific-occurrence", subtype, "OCCURRENCE", 4),
        ]
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_activity_categories (
                        course_id,
                        category_id,
                        name,
                        nature,
                        description,
                        active,
                        requires_manual_review,
                        created_at,
                        updated_at
                    ) VALUES (
                        'curso-ciencia-computacao',
                        %(category_id)s,
                        %(category_id)s,
                        'AC',
                        NULL,
                        TRUE,
                        FALSE,
                        NOW(),
                        NOW()
                    )
                    """,
                    {"category_id": category_id},
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_activity_subcategories (
                        course_id,
                        category_id,
                        subcategory_id,
                        name,
                        description,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (
                        'curso-ciencia-computacao',
                        %(category_id)s,
                        %(subtype)s,
                        %(subtype)s,
                        NULL,
                        TRUE,
                        NOW(),
                        NOW()
                    )
                    """,
                    {"category_id": category_id, "subtype": subtype},
                )
                cursor.executemany(
                    """
                    INSERT INTO sgi_curricular_rules (
                        rule_id,
                        course_id,
                        grade_id,
                        nature,
                        category_id,
                        subtype,
                        admission_year_start,
                        admission_year_end,
                        limit_type,
                        limit_hours,
                        limit_unit,
                        requires_formal_proof,
                        allows_unlisted,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (
                        %(rule_id)s,
                        'curso-ciencia-computacao',
                        'grade-ciencia-computacao-2023',
                        'AC',
                        %(category_id)s,
                        %(subtype)s,
                        2023,
                        NULL,
                        %(limit_type)s,
                        %(limit_hours)s,
                        'HOURS',
                        TRUE,
                        FALSE,
                        TRUE,
                        NOW(),
                        NOW()
                    )
                    """,
                    [
                        {
                            "rule_id": f"rule-{rule_name}-{category_id.lower()}",
                            "category_id": category_id,
                            "subtype": rule_subtype,
                            "limit_type": limit_type,
                            "limit_hours": limit_hours,
                        }
                        for rule_name, rule_subtype, limit_type, limit_hours in rule_rows
                    ],
                )
            ensure_synthetic_rule_versions(
                connection,
                course_id="curso-ciencia-computacao",
                grade_id="grade-ciencia-computacao-2023",
                replace_active=True,
            )
            connection.commit()

    def _insert_category_rule_set(self, *, category_id: str, total_limit: int) -> None:
        rows = [
            ("OCCURRENCE", 30),
            ("SEMESTER", 30),
            ("TOTAL_CATEGORY", total_limit),
        ]
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_activity_categories (
                        course_id,
                        category_id,
                        name,
                        nature,
                        description,
                        active,
                        requires_manual_review,
                        created_at,
                        updated_at
                    ) VALUES (
                        'curso-ciencia-computacao',
                        %(category_id)s,
                        %(category_id)s,
                        'AC',
                        NULL,
                        TRUE,
                        FALSE,
                        NOW(),
                        NOW()
                    )
                    ON CONFLICT (course_id, category_id) DO NOTHING
                    """,
                    {"category_id": category_id},
                )
                for limit_type, limit_hours in rows:
                    cursor.execute(
                        """
                        INSERT INTO sgi_curricular_rules (
                            rule_id,
                            course_id,
                            grade_id,
                            nature,
                            category_id,
                            subtype,
                            admission_year_start,
                            admission_year_end,
                            limit_type,
                            limit_hours,
                            limit_unit,
                            requires_formal_proof,
                            allows_unlisted,
                            active,
                            created_at,
                            updated_at
                        ) VALUES (
                            %(rule_id)s,
                            'curso-ciencia-computacao',
                            'grade-ciencia-computacao-2023',
                            'AC',
                            %(category_id)s,
                            NULL,
                            2023,
                            NULL,
                            %(limit_type)s,
                            %(limit_hours)s,
                            'HOURS',
                            TRUE,
                            FALSE,
                            TRUE,
                            NOW(),
                            NOW()
                        )
                        ON CONFLICT DO NOTHING
                        """,
                        {
                            "rule_id": (
                                f"rule-grade-ciencia-computacao-2023-"
                                f"{category_id.lower()}-{limit_type.lower()}"
                            ),
                            "category_id": category_id,
                            "limit_type": limit_type,
                            "limit_hours": limit_hours,
                        },
                    )
            connection.commit()


if __name__ == "__main__":
    unittest.main()
