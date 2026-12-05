from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
import hashlib
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.accounts import UserProfile
from backend.app.domain.authorization import Capability
from backend.app.domain.audit import AuditActor
from backend.app.infrastructure.academic_repositories import PostgresAcademicRepository
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.notification_repositories import PostgresNotificationRepository
from backend.app.infrastructure.operations_repositories import PostgresOperationalRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.certificate_metadata import CertificateMetadataService
from backend.app.services.academic_rule_versions import academic_rule_version_checksum
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.operations import OperationalService
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.identity_test_support import retain_active_capabilities


class CertificateMetadataApiTests(unittest.TestCase):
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
        self.academic_repository = PostgresAcademicRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.upload_dir = Path(tempfile.mkdtemp(prefix="sgi_upload_test_"))
        self.identity_service = LocalIdentityService(
            repository=self.repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
            certificate_upload_dir=self.upload_dir,
            certificate_upload_max_bytes=2_000_000,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.upload_dir, ignore_errors=True)

    def _create_account(
        self,
        *,
        profile: UserProfile = UserProfile.ALUNO,
        password: str = "SenhaMetadados123",
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Usuario {profile.value}",
                email=f"metadados.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(
                AuditActor.system()
                if profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
                else None
            ),
        )
        if profile == UserProfile.ALUNO:
            # Os testes de metadados exercitam o fluxo acadêmico após a
            # confirmação. O bloqueio de contas pendentes é coberto pelos
            # testes específicos do contrato de identidade.
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    INSERT INTO sgi_account_identity_states (
                        user_id,email_normalized,confirmation_state,identity_version,
                        is_legacy,confirmed_at,created_at,updated_at
                    ) VALUES (%s,%s,'CONFIRMADO',1,FALSE,NOW(),NOW(),NOW())
                    ON CONFLICT (user_id) DO UPDATE SET
                        confirmation_state='CONFIRMADO', confirmed_at=NOW(), updated_at=NOW()
                    """,
                    (account.user_id, account.email),
                )
                connection.commit()
        return account

    def _login_client(self, account, password: str = "SenhaMetadados123"):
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
        client.headers.update(
            {
                "If-Match": '"1"',
                "Idempotency-Key": f"test-upload-{uuid4().hex}",
            }
        )
        return client

    def _profile_payload(self, enrollment: str = "202611001") -> dict[str, object]:
        return {
            "course_id": "curso-ciencia-computacao",
            "grade_id": "grade-ciencia-computacao-2023",
            "enrollment": enrollment,
            "current_period": 2,
            "academic_status": "ATIVO",
            "admission_year": 2026,
        }

    def _metadata_payload(self) -> dict[str, object]:
        return {
            "activity_title": "Semana Acadêmica de Computação",
            "category_id": "AC_NOVA_01",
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
        }

    def _create_draft_with_files(
        self,
        client: TestClient,
        *,
        enrollment: str,
        file_count: int,
    ) -> tuple[str, str, tuple[dict[str, object], ...]]:
        profile_response = client.put(
            "/academic/profile",
            json=self._profile_payload(enrollment=enrollment),
        )
        create_response = client.post(
            "/academic/certificate-metadata",
            json=self._metadata_payload(),
        )
        self.assertEqual(profile_response.status_code, 200, profile_response.text)
        self.assertEqual(create_response.status_code, 200, create_response.text)
        metadata_id = create_response.json()["metadata_id"]
        current_etag = create_response.headers["etag"]
        uploaded: list[dict[str, object]] = []
        for position in range(1, file_count + 1):
            upload = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=f"%PDF-1.4\narquivo-{position}".encode(),
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": f"arquivo-{position}.pdf",
                    "If-Match": current_etag,
                    "Idempotency-Key": f"setup-{position}-{uuid4().hex}",
                },
            )
            self.assertEqual(upload.status_code, 201, upload.text)
            current_etag = upload.headers["etag"]
            uploaded.append(upload.json())
        return metadata_id, current_etag, tuple(uploaded)

    def test_options_without_profile_returns_controlled_state(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            response = client.get("/academic/certificate-metadata/options")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "SEM_PERFIL_ACADEMICO")
        self.assertIsNone(payload["course_id"])
        self.assertEqual(payload["categories"], [])
        self.assertNotIn("user_id", payload)
        self.assertNotIn("password", str(payload).lower())

    def test_student_routes_require_explicit_capability_not_profile_only(self) -> None:
        """V1-H044/RNF-012/CT: ALUNO without grants is denied before queries."""
        account = self._create_account()
        client = self._login_client(account)
        try:
            retain_active_capabilities(self.cluster.dsn, account)
            options_response = client.get("/academic/certificate-metadata/options")
            history_response = client.get("/academic/certificates")
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(options_response.status_code, 403)
        self.assertEqual(history_response.status_code, 403)
        self.assertEqual(create_response.status_code, 403)
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_certificate_metadata_drafts
                    WHERE user_id = %s
                    """,
                    (account.user_id,),
                )
                draft_count = cursor.fetchone()[0]

        self.assertEqual(draft_count, 0)

    def test_options_return_categories_from_student_grade(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(),
            )
            options_response = client.get("/academic/certificate-metadata/options")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(options_response.status_code, 200)
        payload = options_response.json()
        self.assertEqual(payload["status"], "SEM_PROGRESSO")
        self.assertEqual(payload["course_id"], "curso-ciencia-computacao")
        self.assertEqual(payload["grade_id"], "grade-ciencia-computacao-2023")
        self.assertEqual(
            {category["nature"] for category in payload["categories"]},
            {"AC"},
        )
        self.assertEqual(len(payload["categories"]), 18)
        self.assertTrue(
            all(
                category["category_id"].startswith("AC_NOVA_")
                for category in payload["categories"]
            )
        )
        self.assertTrue(any(category["requires_subtype"] for category in payload["categories"]))
        self.assertNotIn("user_id", payload)

    def test_regular_categories_require_active_rule_for_student_grade(self) -> None:
        suffix = uuid4().hex
        no_rule_category_id = f"SEM_REGRA_{suffix}"
        other_grade_category_id = f"OUTRA_GRADE_{suffix}"
        out_of_period_category_id = f"OUTRO_PERIODO_{suffix}"
        inactive_rule_category_id = f"REGRA_INATIVA_{suffix}"
        inactive_category_id = f"CATEGORIA_INATIVA_{suffix}"
        other_grade_id = f"grade-outra-{suffix}"
        category_ids = (
            no_rule_category_id,
            other_grade_category_id,
            out_of_period_category_id,
            inactive_rule_category_id,
            inactive_category_id,
        )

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
                        %s,
                        'curso-ciencia-computacao',
                        %s,
                        TRUE,
                        NOW(),
                        NOW()
                    )
                    """,
                    (other_grade_id, f"Outra grade {suffix}"),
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
                        (category_id, category_id, category_id != inactive_category_id)
                        for category_id in category_ids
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
                        %s,
                        'AC',
                        %s,
                        NULL,
                        %s,
                        %s,
                        'OCCURRENCE',
                        10,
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
                            f"rule-outra-grade-{suffix}",
                            other_grade_id,
                            other_grade_category_id,
                            None,
                            None,
                            True,
                        ),
                        (
                            f"rule-outro-periodo-{suffix}",
                            "grade-ciencia-computacao-2023",
                            out_of_period_category_id,
                            2027,
                            None,
                            True,
                        ),
                        (
                            f"rule-inativa-{suffix}",
                            "grade-ciencia-computacao-2023",
                            inactive_rule_category_id,
                            None,
                            None,
                            False,
                        ),
                        (
                            f"rule-categoria-inativa-{suffix}",
                            "grade-ciencia-computacao-2023",
                            inactive_category_id,
                            None,
                            None,
                            True,
                        ),
                    ],
                )
            connection.commit()

        account = self._create_account()
        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment=f"RULE-{suffix[:20]}"),
            )
            options_response = client.get("/academic/certificate-metadata/options")
            create_responses = [
                client.post(
                    "/academic/certificate-metadata",
                    json={
                        **self._metadata_payload(),
                        "category_id": category_id,
                    },
                )
                for category_id in category_ids
            ]
        finally:
            client.__exit__(None, None, None)
            with psycopg.connect(self.cluster.dsn) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        DELETE FROM sgi_certificate_metadata_drafts
                        WHERE category_id = ANY(%s)
                        """,
                        (list(category_ids),),
                    )
                    cursor.execute(
                        "DELETE FROM sgi_curricular_rules WHERE category_id = ANY(%s)",
                        (list(category_ids),),
                    )
                    cursor.execute(
                        "DELETE FROM sgi_curriculum_grades WHERE grade_id = %s",
                        (other_grade_id,),
                    )
                    cursor.execute(
                        "DELETE FROM sgi_activity_categories WHERE category_id = ANY(%s)",
                        (list(category_ids),),
                    )
                connection.commit()

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(options_response.status_code, 200)
        listed_category_ids = {
            category["category_id"]
            for category in options_response.json()["categories"]
        }
        self.assertTrue(set(category_ids).isdisjoint(listed_category_ids))
        self.assertTrue(
            all(response.status_code == 400 for response in create_responses)
        )

    def test_manual_review_category_remains_available_without_counting_rule(
        self,
    ) -> None:
        account = self._create_account()
        metadata_id: str | None = None

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment=f"MANUAL-{uuid4().hex[:20]}"),
            )
            options_response = client.get("/academic/certificate-metadata/options")
            create_response = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "category_id": "AC_NOVA_NAO_PREVISTA",
                },
            )
            if create_response.status_code == 200:
                metadata_id = create_response.json()["metadata_id"]
        finally:
            client.__exit__(None, None, None)
            if metadata_id is not None:
                with psycopg.connect(self.cluster.dsn) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "DELETE FROM sgi_certificate_metadata_drafts "
                            "WHERE metadata_id = %s",
                            (metadata_id,),
                        )
                    connection.commit()

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(options_response.status_code, 200)
        manual_option = next(
            category
            for category in options_response.json()["categories"]
            if category["category_id"] == "AC_NOVA_NAO_PREVISTA"
        )
        self.assertFalse(manual_option["requires_subtype"])
        self.assertEqual(create_response.status_code, 200)

    def test_subcategories_are_persisted_exposed_and_validated_by_category(
        self,
    ) -> None:
        suffix = uuid4().hex
        first_category_id = f"PESQUISA_{suffix}"
        second_category_id = f"ENSINO_{suffix}"
        active_subcategory_id = f"CURSO_{suffix}"
        second_active_subcategory_id = f"PROJETO_{suffix}"
        inactive_subcategory_id = f"INATIVA_{suffix}"
        metadata_ids: list[str] = []

        with psycopg.connect(self.cluster.dsn) as connection:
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
                        TRUE,
                        FALSE,
                        NOW(),
                        NOW()
                    )
                    """,
                    [
                        (first_category_id, f"Pesquisa {suffix}"),
                        (second_category_id, f"Ensino {suffix}"),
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
                            first_category_id,
                            active_subcategory_id,
                            f"Curso {suffix}",
                            True,
                        ),
                        (
                            first_category_id,
                            inactive_subcategory_id,
                            f"Inativa {suffix}",
                            False,
                        ),
                        (
                            second_category_id,
                            second_active_subcategory_id,
                            f"Projeto {suffix}",
                            True,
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
                        'grade-ciencia-computacao-2023',
                        'AC',
                        %s,
                        %s,
                        NULL,
                        NULL,
                        'OCCURRENCE',
                        10,
                        'HOURS',
                        TRUE,
                        FALSE,
                        TRUE,
                        NOW(),
                        NOW()
                    )
                    """,
                    [
                        (
                            f"rule-specific-{suffix}",
                            first_category_id,
                            active_subcategory_id,
                        ),
                        (f"rule-generic-{suffix}", second_category_id, None),
                        (
                            f"rule-specific-with-generic-{suffix}",
                            second_category_id,
                            second_active_subcategory_id,
                        ),
                    ],
                )
            connection.commit()

        account = self._create_account()
        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment=f"SUB-{suffix[:20]}"),
            )
            options_response = client.get("/academic/certificate-metadata/options")
            missing_subcategory = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "category_id": first_category_id,
                },
            )
            incompatible_subcategory = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "category_id": second_category_id,
                    "subtype": active_subcategory_id,
                },
            )
            inactive_subcategory = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "category_id": first_category_id,
                    "subtype": inactive_subcategory_id,
                },
            )
            generic_fallback_response = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "category_id": second_category_id,
                },
            )
            specific_with_generic_response = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "category_id": second_category_id,
                    "subtype": second_active_subcategory_id,
                },
            )
            valid_response = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "category_id": first_category_id,
                    "subtype": active_subcategory_id,
                },
            )
            for response in (
                generic_fallback_response,
                specific_with_generic_response,
                valid_response,
            ):
                if response.status_code == 200:
                    metadata_ids.append(response.json()["metadata_id"])

            self.assertEqual(profile_response.status_code, 200)
            self.assertEqual(options_response.status_code, 200)
            category = next(
                item
                for item in options_response.json()["categories"]
                if item["category_id"] == first_category_id
            )
            self.assertTrue(category["requires_subtype"])
            self.assertEqual(category["subtypes"], [active_subcategory_id])
            self.assertEqual(
                category["subtype_options"],
                [{"subtype_id": active_subcategory_id, "name": f"Curso {suffix}"}],
            )
            category_with_generic = next(
                item
                for item in options_response.json()["categories"]
                if item["category_id"] == second_category_id
            )
            self.assertFalse(category_with_generic["requires_subtype"])
            self.assertEqual(
                category_with_generic["subtypes"],
                [second_active_subcategory_id],
            )
            self.assertEqual(missing_subcategory.status_code, 400)
            self.assertEqual(incompatible_subcategory.status_code, 400)
            self.assertEqual(inactive_subcategory.status_code, 400)
            self.assertEqual(generic_fallback_response.status_code, 200)
            self.assertEqual(specific_with_generic_response.status_code, 200)
            self.assertEqual(valid_response.status_code, 200)
            self.assertEqual(len(metadata_ids), 3)

            with psycopg.connect(self.cluster.dsn) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT category_id, subtype
                        FROM sgi_certificate_metadata_drafts
                        WHERE metadata_id = ANY(%s)
                        """,
                        (metadata_ids,),
                    )
                    rows = set(cursor.fetchall())
            self.assertEqual(
                rows,
                {
                    (first_category_id, active_subcategory_id),
                    (second_category_id, None),
                    (second_category_id, second_active_subcategory_id),
                },
            )
        finally:
            client.__exit__(None, None, None)
            with psycopg.connect(self.cluster.dsn) as connection:
                with connection.cursor() as cursor:
                    if metadata_ids:
                        cursor.execute(
                            "DELETE FROM sgi_certificate_metadata_drafts "
                            "WHERE metadata_id = ANY(%s)",
                            (metadata_ids,),
                        )
                    cursor.execute(
                        """
                        DELETE FROM sgi_curricular_rules
                        WHERE category_id IN (%s, %s)
                        """,
                        (first_category_id, second_category_id),
                    )
                    cursor.execute(
                        """
                        DELETE FROM sgi_activity_subcategories
                        WHERE course_id = 'curso-ciencia-computacao'
                          AND category_id IN (%s, %s)
                        """,
                        (first_category_id, second_category_id),
                    )
                    cursor.execute(
                        """
                        DELETE FROM sgi_activity_categories
                        WHERE course_id = 'curso-ciencia-computacao'
                          AND category_id IN (%s, %s)
                        """,
                        (first_category_id, second_category_id),
                    )
                connection.commit()

    def test_student_creates_certificate_metadata_without_file_or_user_payload(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611002"),
            )
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        payload = create_response.json()
        self.assertIn("metadata_id", payload)
        self.assertEqual(payload["course_id"], "curso-ciencia-computacao")
        self.assertEqual(payload["grade_id"], "grade-ciencia-computacao-2023")
        self.assertEqual(payload["category_id"], "AC_NOVA_01")
        self.assertEqual(payload["category_nature"], "AC")
        self.assertEqual(payload["status"], "METADADOS_PREENCHIDOS")
        self.assertNotIn("user_id", payload)
        self.assertNotIn("profile_id", payload)
        self.assertNotIn("file", str(payload).lower())
        self.assertNotIn("upload", str(payload).lower())

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT user_id, profile_id, course_id, grade_id, status
                    FROM sgi_certificate_metadata_drafts
                    WHERE metadata_id = %s
                    """,
                    (payload["metadata_id"],),
                )
                row = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT actor_user_id, detail
                    FROM sgi_audit_events
                    WHERE action_type = 'CERTIFICATE_METADATA_CREATED'
                      AND detail LIKE %s
                    """,
                    (f"%metadata_id={payload['metadata_id']};%",),
                )
                audit_rows = cursor.fetchall()

        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row[0], account.user_id)
        self.assertEqual(row[2], "curso-ciencia-computacao")
        self.assertEqual(row[3], "grade-ciencia-computacao-2023")
        self.assertEqual(row[4], "METADADOS_PREENCHIDOS")
        self.assertEqual(
            audit_rows,
            [
                (
                    account.user_id,
                    (
                        "entity=certificate_metadata;"
                        f"metadata_id={payload['metadata_id']};result=SUCCESS"
                    ),
                )
            ],
        )

    def test_database_rejects_mismatched_course_grade_metadata(self) -> None:
        account = self._create_account()
        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611005"),
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT profile_id
                    FROM sgi_academic_profiles
                    WHERE user_id = %s
                    """,
                    (account.user_id,),
                )
                row = cursor.fetchone()
                self.assertIsNotNone(row)
                assert row is not None
                profile_id = row[0]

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
                        'curso-incompativel',
                        'Curso Incompatível',
                        'INCOMP',
                        TRUE,
                        NOW(),
                        NOW()
                    )
                    """
                )

                with self.assertRaises(psycopg.errors.ForeignKeyViolation):
                    cursor.execute(
                        """
                        INSERT INTO sgi_certificate_metadata_drafts (
                            metadata_id,
                            user_id,
                            profile_id,
                            course_id,
                            grade_id,
                            category_id,
                            category_nature,
                            subtype,
                            activity_title,
                            declared_hours,
                            realization_month,
                            realization_year,
                            reference_semester,
                            responsible_institution,
                            proof_type,
                            status,
                            created_at,
                            updated_at
                        ) VALUES (
                            'metadata-grade-course-invalido',
                            %s,
                            %s,
                            'curso-incompativel',
                            'grade-ciencia-computacao-v0',
                            'AC',
                            'AC',
                            NULL,
                            'Semana Acadêmica',
                            12,
                            4,
                            2026,
                            '2026.1',
                            'Instituto de Computação',
                            'Certificado digital',
                            'METADADOS_PREENCHIDOS',
                            NOW(),
                            NOW()
                        )
                        """,
                        (account.user_id, profile_id),
                    )
            connection.rollback()

    def test_route_rejects_missing_authentication_and_non_student(self) -> None:
        with TestClient(self.app) as client:
            unauthenticated_get = client.get("/academic/certificate-metadata/options")
            unauthenticated_post = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )

        account = self._create_account(profile=UserProfile.VALIDADOR)
        client = self._login_client(account)
        try:
            validator_get = client.get("/academic/certificate-metadata/options")
            validator_post = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(unauthenticated_get.status_code, 401)
        self.assertEqual(unauthenticated_post.status_code, 401)
        self.assertEqual(validator_get.status_code, 403)
        self.assertEqual(validator_post.status_code, 403)

    def test_create_rejects_user_course_grade_and_file_fields_in_payload(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611003"),
            )
            injected_response = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "user_id": "outro-usuario",
                    "course_id": "curso-outro",
                    "grade_id": "grade-outra",
                    "file": "arquivo.pdf",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(injected_response.status_code, 422)

    def test_create_rejects_invalid_metadata_fields_granularly(self) -> None:
        account = self._create_account()
        future_year = datetime.now(UTC).year + 2
        invalid_cases = (
            ("titulo_curto", {"activity_title": "AB"}, 400),
            ("semestre_fora_do_formato", {"reference_semester": "2026.3"}, 400),
            ("ano_futuro_alem_do_permitido", {"realization_year": future_year}, 400),
            ("carga_horaria_fora_do_intervalo", {"declared_hours": 1001}, 422),
        )

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611006"),
            )
            self.assertEqual(profile_response.status_code, 200)

            for case_name, override, expected_status in invalid_cases:
                with self.subTest(case=case_name):
                    response = client.post(
                        "/academic/certificate-metadata",
                        json={**self._metadata_payload(), **override},
                    )
                    self.assertEqual(response.status_code, expected_status)
                    self.assertIn("detail", response.json())
        finally:
            client.__exit__(None, None, None)

    def test_create_rejects_missing_profile_rules_subtype_and_invalid_category(self) -> None:
        first_account = self._create_account()
        client = self._login_client(first_account)
        try:
            missing_profile = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
        finally:
            client.__exit__(None, None, None)

        second_account = self._create_account()
        second_client = self._login_client(second_account)
        try:
            profile_response = second_client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611004"),
            )
            subtype_response = second_client.post(
                "/academic/certificate-metadata",
                json={**self._metadata_payload(), "subtype": "Curso livre"},
            )
            invalid_category = second_client.post(
                "/academic/certificate-metadata",
                json={**self._metadata_payload(), "category_nature": "EXTENSAO"},
            )
            self._remove_default_curricular_requirements()
            no_rule_options = second_client.get("/academic/certificate-metadata/options")
            no_rule_create = second_client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
        finally:
            second_client.__exit__(None, None, None)

        self.assertEqual(missing_profile.status_code, 400)
        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(subtype_response.status_code, 400)
        self.assertEqual(invalid_category.status_code, 422)
        self.assertEqual(no_rule_options.status_code, 200)
        self.assertEqual(no_rule_options.json()["status"], "SEM_REGRA_CURRICULAR")
        self.assertEqual(no_rule_create.status_code, 400)

    def test_student_uploads_certificate_file_for_own_metadata(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611007"),
            )
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(upload_response.status_code, 201)
        payload = upload_response.json()
        self.assertEqual(payload["metadata_id"], metadata_id)
        self.assertEqual(payload["original_filename"], "certificado.pdf")
        self.assertEqual(payload["extension"], "pdf")
        self.assertEqual(payload["mime_type"], "application/pdf")
        self.assertNotIn("storage_path", payload)
        self.assertNotIn("user_id", payload)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT user_id, storage_reference, content_hash_algorithm,
                           content_hash, storage_path, extension, size_bytes, mime_type
                    FROM sgi_certificate_file_references
                    WHERE metadata_id = %s
                    """,
                    (metadata_id,),
                )
                row = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'sgi_certificate_file_references'
                      AND data_type = 'bytea'
                    """
                )
                binary_columns = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT actor_user_id, detail
                    FROM sgi_audit_events
                    WHERE action_type = 'CERTIFICATE_FILE_ATTACHED'
                      AND detail LIKE %s
                    """,
                    (f"%metadata_id={metadata_id};%",),
                )
                audit_rows = cursor.fetchall()

        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row[0], account.user_id)
        self.assertRegex(row[1], r"^ev1_[0-9a-f]{32}$")
        self.assertEqual(row[2], "sha256-v1")
        self.assertEqual(
            row[3],
            hashlib.sha256(b"%PDF-1.4\nconteudo").hexdigest(),
        )
        self.assertIsNone(row[4])
        self.assertEqual(row[5], "pdf")
        self.assertEqual(row[6], len(b"%PDF-1.4\nconteudo"))
        self.assertEqual(row[7], "application/pdf")
        self.assertEqual(binary_columns, [])
        verification = self.app.state.evidence_storage.verify(
            row[1],
            expected_integrity=None,
        )
        self.assertTrue(verification.exists)
        self.assertEqual(
            audit_rows,
            [
                (
                    account.user_id,
                    (
                        "entity=certificate_metadata;"
                        f"metadata_id={metadata_id};result=SUCCESS"
                    ),
                )
            ],
        )

    def test_upload_accepts_second_file_and_preserves_ordered_collection(
        self,
    ) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611010"),
            )
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
            first_upload = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nprimeiro",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "primeiro.pdf",
                },
            )
            second_upload = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nsegundo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "segundo.pdf",
                    "If-Match": first_upload.headers["etag"],
                    "Idempotency-Key": f"second-upload-{uuid4().hex}",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(first_upload.status_code, 201)
        self.assertEqual(second_upload.status_code, 201)
        self.assertEqual(first_upload.json()["position"], 1)
        self.assertEqual(second_upload.json()["position"], 2)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT original_filename, storage_reference, storage_path,
                           draft_position
                    FROM sgi_certificate_file_references
                    WHERE metadata_id = %s
                    ORDER BY draft_position
                    """,
                    (metadata_id,),
                )
                rows = cursor.fetchall()

        self.assertEqual([row[0] for row in rows], ["primeiro.pdf", "segundo.pdf"])
        self.assertEqual([row[3] for row in rows], [1, 2])
        for row in rows:
            self.assertTrue(
                self.app.state.evidence_storage.verify(
                    row[1],
                    expected_integrity=None,
                ).exists
            )
            self.assertIsNone(row[2])
        upload_files = list(self.upload_dir.rglob("*.bin"))
        self.assertEqual(len(upload_files), 2)

    def test_collection_idempotency_limit_and_detach_preserve_authoritative_order(
        self,
    ) -> None:
        account = self._create_account()
        client = self._login_client(account)
        try:
            client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611099"),
            )
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
            idempotency_key = f"idempotency-{uuid4().hex}"
            first_headers = {
                "Content-Type": "application/pdf",
                "X-SGI-Filename": "arquivo-1.pdf",
                "If-Match": create_response.headers["etag"],
                "Idempotency-Key": idempotency_key,
            }
            first = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\narquivo-1",
                headers=first_headers,
            )
            replay = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\narquivo-1",
                headers=first_headers,
            )
            conflict = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo-diferente",
                headers=first_headers,
            )

            current_etag = first.headers["etag"]
            uploaded = [first.json()]
            for position in range(2, 6):
                response = client.post(
                    f"/academic/certificate-metadata/{metadata_id}/file",
                    content=f"%PDF-1.4\narquivo-{position}".encode(),
                    headers={
                        "Content-Type": "application/pdf",
                        "X-SGI-Filename": f"arquivo-{position}.pdf",
                        "If-Match": current_etag,
                        "Idempotency-Key": f"upload-{position}-{uuid4().hex}",
                    },
                )
                self.assertEqual(response.status_code, 201, response.text)
                current_etag = response.headers["etag"]
                uploaded.append(response.json())

            sixth = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\narquivo-6",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "arquivo-6.pdf",
                    "If-Match": current_etag,
                    "Idempotency-Key": f"upload-6-{uuid4().hex}",
                },
            )
            collection_before = client.get(
                f"/academic/certificate-metadata/{metadata_id}/files"
            )
            detach = client.delete(
                f"/academic/certificate-metadata/{metadata_id}/files/{uploaded[2]['file_id']}",
                headers={"If-Match": current_etag},
            )
            collection_after = client.get(
                f"/academic/certificate-metadata/{metadata_id}/files"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(first.status_code, 201)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(replay.headers["etag"], first.headers["etag"])
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(
            conflict.json()["detail"]["code"], "IDEMPOTENCY_KEY_REUSED"
        )
        self.assertEqual(sixth.status_code, 409)
        self.assertEqual(
            sixth.json()["detail"]["code"], "COLLECTION_LIMIT_REACHED"
        )
        self.assertEqual(collection_before.status_code, 200)
        self.assertEqual(
            [item["position"] for item in collection_before.json()["files"]],
            [1, 2, 3, 4, 5],
        )
        self.assertEqual(detach.status_code, 204)
        self.assertEqual(collection_after.status_code, 200)
        self.assertEqual(collection_after.headers["etag"], detach.headers["etag"])
        self.assertEqual(
            [item["position"] for item in collection_after.json()["files"]],
            [1, 2, 3, 4],
        )
        self.assertEqual(
            [item["original_filename"] for item in collection_after.json()["files"]],
            ["arquivo-1.pdf", "arquivo-2.pdf", "arquivo-4.pdf", "arquivo-5.pdf"],
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            attach_audits = connection.execute(
                """
                SELECT COUNT(*)
                FROM sgi_audit_events
                WHERE actor_user_id = %s
                  AND action_type = 'CERTIFICATE_FILE_ATTACHED'
                """,
                (account.user_id,),
            ).fetchone()[0]
        self.assertEqual(attach_audits, 5)
        self.assertEqual(len(list(self.upload_dir.rglob("*.bin"))), 5)

    def test_lost_upload_response_replays_one_committed_effect(self) -> None:
        account = self._create_account()
        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment=f"RETRY-{uuid4().hex[:16]}"),
            )
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
            original_etag = create_response.headers["etag"]
            idempotency_key = f"lost-response-{uuid4().hex}"
            headers = {
                "Content-Type": "application/pdf",
                "X-SGI-Filename": "resposta-perdida.pdf",
                "If-Match": original_etag,
                "Idempotency-Key": idempotency_key,
            }

            committed_but_unobserved = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nresposta-perdida",
                headers=headers,
            )
            replay = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nresposta-perdida",
                headers=headers,
            )
            collection = client.get(
                f"/academic/certificate-metadata/{metadata_id}/files"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(committed_but_unobserved.status_code, 201)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), committed_but_unobserved.json())
        self.assertEqual(replay.headers["etag"], committed_but_unobserved.headers["etag"])
        self.assertEqual(collection.status_code, 200)
        self.assertEqual(collection.headers["etag"], replay.headers["etag"])
        self.assertEqual(len(collection.json()["files"]), 1)
        self.assertEqual(
            collection.json()["files"][0]["file_id"],
            replay.json()["file_id"],
        )
        self.assertEqual(collection.json()["files"][0]["position"], 1)

        with psycopg.connect(self.cluster.dsn) as connection:
            row = connection.execute(
                """
                SELECT draft.version,
                       COUNT(file_reference.file_id) FILTER (
                           WHERE file_reference.detached_at IS NULL
                       ) AS active_files,
                       COUNT(DISTINCT revision.revision_id) AS revisions
                FROM sgi_certificate_metadata_drafts AS draft
                LEFT JOIN sgi_certificate_file_references AS file_reference
                  ON file_reference.metadata_id = draft.metadata_id
                LEFT JOIN sgi_certificate_revisions AS revision
                  ON revision.metadata_id = draft.metadata_id
                WHERE draft.metadata_id = %s
                GROUP BY draft.version
                """,
                (metadata_id,),
            ).fetchone()
            attach_audits = connection.execute(
                """
                SELECT COUNT(*)
                FROM sgi_audit_events
                WHERE actor_user_id = %s
                  AND action_type = 'CERTIFICATE_FILE_ATTACHED'
                """,
                (account.user_id,),
            ).fetchone()[0]

        self.assertEqual(row, (2, 1, 0))
        self.assertEqual(attach_audits, 1)
        self.assertEqual(len(list(self.upload_dir.rglob("*.bin"))), 1)

    def test_concurrent_uploads_from_four_items_allow_exactly_one_fifth(self) -> None:
        account = self._create_account()
        first_client = self._login_client(account)
        second_client = self._login_client(account)
        service = self.app.state.certificate_metadata_service
        original_attach = service.attach_file_for_student
        barrier = threading.Barrier(2)

        def synchronized_attach(*args, **kwargs):
            barrier.wait(timeout=10)
            return original_attach(*args, **kwargs)

        try:
            metadata_id, current_etag, existing = self._create_draft_with_files(
                first_client,
                enrollment=f"CONC-ATTACH-{uuid4().hex[:12]}",
                file_count=4,
            )
            service.attach_file_for_student = synchronized_attach

            def upload(client: TestClient, suffix: str):
                return client.post(
                    f"/academic/certificate-metadata/{metadata_id}/file",
                    content=f"%PDF-1.4\nconcorrente-{suffix}".encode(),
                    headers={
                        "Content-Type": "application/pdf",
                        "X-SGI-Filename": f"concorrente-{suffix}.pdf",
                        "If-Match": current_etag,
                        "Idempotency-Key": f"concurrent-{suffix}-{uuid4().hex}",
                    },
                )

            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = (
                    executor.submit(upload, first_client, "a"),
                    executor.submit(upload, second_client, "b"),
                )
                responses = [future.result(timeout=30) for future in futures]
        finally:
            service.attach_file_for_student = original_attach
            first_client.__exit__(None, None, None)
            second_client.__exit__(None, None, None)

        self.assertEqual(sorted(response.status_code for response in responses), [201, 412])
        conflict = next(response for response in responses if response.status_code == 412)
        winner = next(response for response in responses if response.status_code == 201)
        self.assertEqual(conflict.json()["detail"]["code"], "VERSION_CONFLICT")
        self.assertEqual(winner.json()["position"], 5)

        with psycopg.connect(self.cluster.dsn) as connection:
            active_rows = connection.execute(
                """
                SELECT file_id, draft_position
                FROM sgi_certificate_file_references
                WHERE metadata_id = %s AND detached_at IS NULL
                ORDER BY draft_position
                """,
                (metadata_id,),
            ).fetchall()
            version = connection.execute(
                "SELECT version FROM sgi_certificate_metadata_drafts WHERE metadata_id = %s",
                (metadata_id,),
            ).fetchone()[0]
            attach_audits = connection.execute(
                """
                SELECT COUNT(*) FROM sgi_audit_events
                WHERE actor_user_id = %s
                  AND action_type = 'CERTIFICATE_FILE_ATTACHED'
                """,
                (account.user_id,),
            ).fetchone()[0]
            revisions = connection.execute(
                "SELECT COUNT(*) FROM sgi_certificate_revisions WHERE metadata_id = %s",
                (metadata_id,),
            ).fetchone()[0]

        self.assertEqual([row[1] for row in active_rows], [1, 2, 3, 4, 5])
        self.assertEqual({row[0] for row in active_rows[:4]}, {item["file_id"] for item in existing})
        self.assertEqual(active_rows[4][0], winner.json()["file_id"])
        self.assertEqual(version, 6)
        self.assertEqual(attach_audits, 5)
        self.assertEqual(revisions, 0)
        self.assertEqual(len(list(self.upload_dir.rglob("*.bin"))), 5)

    def test_concurrent_detach_same_item_is_one_effect_with_shared_final_etag(self) -> None:
        account = self._create_account()
        first_client = self._login_client(account)
        second_client = self._login_client(account)
        service = self.app.state.certificate_metadata_service
        original_detach = service.detach_file_for_student
        barrier = threading.Barrier(2)

        def synchronized_detach(*args, **kwargs):
            barrier.wait(timeout=10)
            return original_detach(*args, **kwargs)

        try:
            metadata_id, current_etag, uploaded = self._create_draft_with_files(
                first_client,
                enrollment=f"CONC-SAME-{uuid4().hex[:14]}",
                file_count=3,
            )
            target_file_id = uploaded[1]["file_id"]
            service.detach_file_for_student = synchronized_detach

            def detach(client: TestClient):
                return client.delete(
                    f"/academic/certificate-metadata/{metadata_id}/files/{target_file_id}",
                    headers={"If-Match": current_etag},
                )

            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = (
                    executor.submit(detach, first_client),
                    executor.submit(detach, second_client),
                )
                responses = [future.result(timeout=30) for future in futures]
        finally:
            service.detach_file_for_student = original_detach
            first_client.__exit__(None, None, None)
            second_client.__exit__(None, None, None)

        self.assertEqual([response.status_code for response in responses], [204, 204])
        self.assertEqual({response.headers["etag"] for response in responses}, {'"5"'})

        with psycopg.connect(self.cluster.dsn) as connection:
            rows = connection.execute(
                """
                SELECT file_id, draft_position, detached_at, storage_reference
                FROM sgi_certificate_file_references
                WHERE metadata_id = %s
                ORDER BY uploaded_at
                """,
                (metadata_id,),
            ).fetchall()
            version = connection.execute(
                "SELECT version FROM sgi_certificate_metadata_drafts WHERE metadata_id = %s",
                (metadata_id,),
            ).fetchone()[0]
            detach_audits = connection.execute(
                """
                SELECT COUNT(*) FROM sgi_audit_events
                WHERE actor_user_id = %s
                  AND action_type = 'CERTIFICATE_FILE_DETACHED'
                """,
                (account.user_id,),
            ).fetchone()[0]
            revisions = connection.execute(
                "SELECT COUNT(*) FROM sgi_certificate_revisions WHERE metadata_id = %s",
                (metadata_id,),
            ).fetchone()[0]

        target = next(row for row in rows if row[0] == target_file_id)
        active = [row for row in rows if row[2] is None]
        self.assertIsNone(target[1])
        self.assertIsNotNone(target[2])
        self.assertTrue(self.app.state.evidence_storage.verify(target[3], expected_integrity=None).exists)
        self.assertEqual([row[1] for row in active], [1, 2])
        self.assertEqual(version, 5)
        self.assertEqual(detach_audits, 1)
        self.assertEqual(revisions, 0)
        self.assertEqual(len(list(self.upload_dir.rglob("*.bin"))), 3)

    def test_concurrent_detach_different_items_has_one_winner_and_one_conflict(self) -> None:
        account = self._create_account()
        first_client = self._login_client(account)
        second_client = self._login_client(account)
        service = self.app.state.certificate_metadata_service
        original_detach = service.detach_file_for_student
        barrier = threading.Barrier(2)

        def synchronized_detach(*args, **kwargs):
            barrier.wait(timeout=10)
            return original_detach(*args, **kwargs)

        try:
            metadata_id, current_etag, uploaded = self._create_draft_with_files(
                first_client,
                enrollment=f"CONC-DIFF-{uuid4().hex[:14]}",
                file_count=3,
            )
            service.detach_file_for_student = synchronized_detach

            def detach(client: TestClient, file_id: str):
                return client.delete(
                    f"/academic/certificate-metadata/{metadata_id}/files/{file_id}",
                    headers={"If-Match": current_etag},
                )

            requests = (
                (first_client, str(uploaded[0]["file_id"])),
                (second_client, str(uploaded[1]["file_id"])),
            )
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(detach, client, file_id) for client, file_id in requests]
                responses = [future.result(timeout=30) for future in futures]
        finally:
            service.detach_file_for_student = original_detach
            first_client.__exit__(None, None, None)
            second_client.__exit__(None, None, None)

        self.assertEqual(sorted(response.status_code for response in responses), [204, 412])
        conflict = next(response for response in responses if response.status_code == 412)
        self.assertEqual(conflict.json()["detail"]["code"], "VERSION_CONFLICT")
        winner_index = next(index for index, response in enumerate(responses) if response.status_code == 204)
        winner_file_id = requests[winner_index][1]
        loser_file_id = requests[1 - winner_index][1]

        with psycopg.connect(self.cluster.dsn) as connection:
            rows = connection.execute(
                """
                SELECT file_id, draft_position, detached_at
                FROM sgi_certificate_file_references
                WHERE metadata_id = %s
                ORDER BY uploaded_at
                """,
                (metadata_id,),
            ).fetchall()
            version = connection.execute(
                "SELECT version FROM sgi_certificate_metadata_drafts WHERE metadata_id = %s",
                (metadata_id,),
            ).fetchone()[0]
            detach_audits = connection.execute(
                """
                SELECT COUNT(*) FROM sgi_audit_events
                WHERE actor_user_id = %s
                  AND action_type = 'CERTIFICATE_FILE_DETACHED'
                """,
                (account.user_id,),
            ).fetchone()[0]
            revisions = connection.execute(
                "SELECT COUNT(*) FROM sgi_certificate_revisions WHERE metadata_id = %s",
                (metadata_id,),
            ).fetchone()[0]

        winner = next(row for row in rows if row[0] == winner_file_id)
        loser = next(row for row in rows if row[0] == loser_file_id)
        active = [row for row in rows if row[2] is None]
        self.assertIsNone(winner[1])
        self.assertIsNotNone(winner[2])
        self.assertIsNotNone(loser[1])
        self.assertIsNone(loser[2])
        self.assertEqual([row[1] for row in active], [1, 2])
        self.assertEqual(version, 5)
        self.assertEqual(detach_audits, 1)
        self.assertEqual(revisions, 0)
        self.assertEqual(len(list(self.upload_dir.rglob("*.bin"))), 3)

    def test_upload_rejects_invalid_file_inputs(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611008"),
            )
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
            invalid_extension = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"conteudo",
                headers={
                    "Content-Type": "text/plain",
                    "X-SGI-Filename": "comprovante.txt",
                },
            )
            oversized = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\n" + (b"a" * 2_000_000),
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                },
            )
            mismatched_content_type = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "image/png",
                    "X-SGI-Filename": "certificado.pdf",
                },
            )
            forged_signature = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"nao e pdf",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(invalid_extension.status_code, 400)
        self.assertEqual(oversized.status_code, 413)
        self.assertEqual(mismatched_content_type.status_code, 400)
        self.assertEqual(forged_signature.status_code, 400)

    def test_upload_requires_authentication_and_own_metadata(self) -> None:
        owner = self._create_account()
        other_student = self._create_account()

        owner_client = self._login_client(owner)
        try:
            profile_response = owner_client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611009"),
            )
            create_response = owner_client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
        finally:
            owner_client.__exit__(None, None, None)

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                    "If-Match": '"1"',
                    "Idempotency-Key": f"unauthenticated-{uuid4().hex}",
                },
            )

        other_client = self._login_client(other_student)
        try:
            other_response = other_client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                },
            )
            unknown_response = other_client.post(
                f"/academic/certificate-metadata/{uuid4()}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "nao-deve-ser-processado.pdf",
                },
            )
        finally:
            other_client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(other_response.status_code, 404)
        self.assertEqual(unknown_response.status_code, other_response.status_code)
        self.assertEqual(unknown_response.json(), other_response.json())
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_certificate_file_references
                    WHERE metadata_id = %s
                    """,
                    (metadata_id,),
                )
                file_count = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT detail
                    FROM sgi_audit_events
                    WHERE actor_user_id = %s
                      AND action_type = 'STUDENT_CERTIFICATE_ACCESS_DENIED'
                      AND detail LIKE '%%operation=FILE_UPLOAD%%'
                    ORDER BY occurred_at
                    """,
                    (other_student.user_id,),
                )
                denied_audits = [row[0] for row in cursor.fetchall()]

        self.assertEqual(file_count, 0)
        self.assertEqual(len(denied_audits), 2)
        self.assertTrue(all("result=DENIED" in detail for detail in denied_audits))
        self.assertTrue(all("filename" not in detail.lower() for detail in denied_audits))

    def test_student_submits_certificate_after_metadata_and_file(self) -> None:
        account = self._create_account()

        client = self._login_client(account)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611011"),
            )
            create_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                },
            )
            submit_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": upload_response.headers["etag"]},
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(upload_response.status_code, 201)
        self.assertEqual(submit_response.status_code, 200)
        payload = submit_response.json()
        self.assertEqual(payload["metadata_id"], metadata_id)
        self.assertEqual(payload["course_id"], "curso-ciencia-computacao")
        self.assertEqual(payload["grade_id"], "grade-ciencia-computacao-2023")
        self.assertEqual(payload["docente_status"], "SUBMETIDO")
        self.assertEqual(
            payload["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )
        self.assertIn("Envio recebido pelo SGI", payload["message"])
        self.assertNotIn("user_id", payload)
        self.assertNotIn("profile_id", payload)
        self.assertNotIn("storage_path", payload)
        self.assertEqual(len(payload["academic_rule_checksum"]), 64)
        self.assertEqual(
            payload["academic_calculation_snapshot"]["schema_version"], 1
        )
        self.assertEqual(
            payload["academic_calculation_snapshot"]["course"]["course_id"],
            "curso-ciencia-computacao",
        )
        self.assertFalse(payload["submitted_outside_deadline"])

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        user_id,
                        profile_id,
                        course_id,
                        grade_id,
                        docente_status,
                        institutional_status,
                        academic_rule_version_id,
                        academic_rule_checksum,
                        academic_calculation_snapshot
                    FROM sgi_submitted_certificates
                    WHERE metadata_id = %s
                    """,
                    (metadata_id,),
                )
                row = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT actor_kind, actor_user_id, action_type, detail
                    FROM sgi_audit_events
                    WHERE action_type = 'CERTIFICATE_SUBMITTED'
                      AND detail LIKE %s
                    """,
                    (f"%certificate_id={payload['certificate_id']};%",),
                )
                audit_rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT
                        outbox.status,
                        task.status,
                        outbox.idempotency_key,
                        task.idempotency_key,
                        outbox.correlation_id,
                        task.correlation_id
                    FROM sgi_notification_outbox AS outbox
                    INNER JOIN sgi_task_queue AS task
                      ON task.metadata->>'outbox_id' = outbox.outbox_id
                    WHERE outbox.related_entity_id = %s
                      AND outbox.event_type = 'SUBMISSAO_RECEBIDA'
                      AND outbox.channel = 'INTERNAL'
                      AND outbox.recipient_user_id = %s
                    """,
                    (payload["certificate_id"], account.user_id),
                )
                operational_rows = cursor.fetchall()

        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row[0], account.user_id)
        self.assertEqual(row[2], "curso-ciencia-computacao")
        self.assertEqual(row[3], "grade-ciencia-computacao-2023")
        self.assertEqual(row[4], "SUBMETIDO")
        self.assertEqual(row[5], "SEM_ENCAMINHAMENTO_INSTITUCIONAL")
        self.assertEqual(row[6], payload["academic_rule_version_id"])
        self.assertEqual(row[7], payload["academic_rule_checksum"])
        self.assertEqual(row[8], payload["academic_calculation_snapshot"])
        self.assertEqual(
            audit_rows,
            [
                (
                    "USER",
                    account.user_id,
                    "CERTIFICATE_SUBMITTED",
                    (
                        f"entity=certificate;certificate_id={payload['certificate_id']};"
                        f"revision_id={payload['revision_id']};revision_number=1;"
                        "result=SUBMETIDO;outside_deadline=False"
                    ),
                )
            ],
        )
        self.assertEqual(len(operational_rows), 1)
        self.assertEqual(operational_rows[0][0:2], ("DELIVERED", "SUCCEEDED"))
        self.assertTrue(operational_rows[0][2].startswith("sgi:notif:"))
        self.assertTrue(operational_rows[0][3].startswith("sgi:task:"))
        self.assertEqual(operational_rows[0][4], operational_rows[0][5])

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            active_version = connection.execute(
                """
                SELECT canonical_content, approved_by
                FROM sgi_academic_rule_versions
                WHERE rule_version_id = %s
                """,
                (payload["academic_rule_version_id"],),
            ).fetchone()
            assert active_version is not None
            later_content = dict(active_version["canonical_content"])
            later_content["synthetic_later_revision"] = uuid4().hex
            later_checksum = academic_rule_version_checksum(later_content)
            connection.execute(
                """
                INSERT INTO sgi_academic_rule_versions (
                    rule_version_id, course_id, grade_id, version_number,
                    checksum, canonical_content, effective_from, effective_to,
                    status, state_version, approved_by, approved_at, created_at
                ) SELECT
                    %s, course_id, grade_id,
                    (SELECT MAX(version_number) + 1
                     FROM sgi_academic_rule_versions
                     WHERE course_id = current.course_id AND grade_id = current.grade_id),
                    %s, %s, NOW(), NULL, 'PENDING_ACTIVATION', 1,
                    %s, NOW(), NOW()
                FROM sgi_academic_rule_versions AS current
                WHERE current.rule_version_id = %s
                """,
                (
                    f"later-version-{uuid4()}",
                    later_checksum,
                    Jsonb(later_content),
                    active_version["approved_by"],
                    payload["academic_rule_version_id"],
                ),
            )
            preserved = connection.execute(
                """
                SELECT academic_rule_version_id, academic_rule_checksum,
                       academic_calculation_snapshot
                FROM sgi_submitted_certificates
                WHERE certificate_id = %s
                """,
                (payload["certificate_id"],),
            ).fetchone()
            connection.commit()
        assert preserved is not None
        self.assertEqual(
            preserved["academic_rule_version_id"], payload["academic_rule_version_id"]
        )
        self.assertEqual(
            preserved["academic_rule_checksum"], payload["academic_rule_checksum"]
        )
        self.assertEqual(
            preserved["academic_calculation_snapshot"],
            payload["academic_calculation_snapshot"],
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        event_type,
                        channel,
                        title,
                        related_entity_type,
                        related_entity_id
                    FROM sgi_notification_events
                    WHERE recipient_user_id = %s
                    ORDER BY created_at DESC
                    """,
                    (account.user_id,),
                )
                notification_rows = cursor.fetchall()

        certificate_notifications = [
            notification
            for notification in notification_rows
            if notification[0] == "SUBMISSAO_RECEBIDA"
        ]
        self.assertEqual(len(certificate_notifications), 1)
        notification = certificate_notifications[0]
        self.assertEqual(notification[1], "INTERNAL")
        self.assertEqual(notification[2], "Submissão recebida")
        self.assertEqual(notification[3], "submitted_certificate")
        self.assertEqual(notification[4], payload["certificate_id"])

    def test_student_resumes_draft_and_stale_writer_cannot_overwrite(self) -> None:
        account = self._create_account()
        creator = self._login_client(account)
        try:
            creator.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611021"),
            )
            create_response = creator.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
        finally:
            creator.__exit__(None, None, None)

        metadata_id = create_response.json()["metadata_id"]
        initial_etag = create_response.headers["etag"]
        first_session = self._login_client(account)
        second_session = self._login_client(account)
        try:
            resumed = first_session.get("/academic/certificate-metadata/current")
            winner = first_session.put(
                f"/academic/certificate-metadata/{metadata_id}",
                json={
                    **self._metadata_payload(),
                    "activity_title": "Alteração vencedora",
                },
                headers={"If-Match": initial_etag},
            )
            conflict = second_session.put(
                f"/academic/certificate-metadata/{metadata_id}",
                json={
                    **self._metadata_payload(),
                    "activity_title": "Alteração obsoleta",
                },
                headers={"If-Match": initial_etag},
            )
        finally:
            first_session.__exit__(None, None, None)
            second_session.__exit__(None, None, None)

        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(resumed.json()["metadata_id"], metadata_id)
        self.assertEqual(resumed.headers["etag"], initial_etag)
        self.assertEqual(winner.status_code, 200)
        self.assertEqual(conflict.status_code, 412)
        self.assertEqual(conflict.json()["detail"]["code"], "VERSION_CONFLICT")
        self.assertNotIn("Alteração vencedora", str(conflict.json()))
        self.assertNotIn("Alteração obsoleta", str(conflict.json()))
        self.assertEqual(winner.json()["version"], create_response.json()["version"] + 1)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT activity_title, version
                    FROM sgi_certificate_metadata_drafts
                    WHERE metadata_id = %s
                    """,
                    (metadata_id,),
                )
                persisted = cursor.fetchone()

        self.assertEqual(persisted, ("Alteração vencedora", winner.json()["version"]))

    def test_submission_fails_closed_without_audit_service(self) -> None:
        account = self._create_account()
        client = self._login_client(account)
        try:
            client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611019"),
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-sem-auditoria.pdf",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(metadata_response.status_code, 200)
        self.assertEqual(upload_response.status_code, 201)
        service_without_audit = CertificateMetadataService(
            repository=self.academic_repository,
            evidence_storage=self.app.state.evidence_storage,
            max_upload_bytes=2_000_000,
            current_capability_repository=self.app.state.privilege_repository,
            current_account_repository=self.repository,
        )

        with self.assertRaisesRegex(RuntimeError, "Audit service is required"):
            service_without_audit.submit_certificate_for_student(
                account,
                metadata_id=metadata_id,
            )

        self.assertIsNone(
            self.academic_repository.get_submitted_certificate_by_metadata_id(
                metadata_id
            )
        )

    def test_submission_rolls_back_academic_audit_outbox_and_task_before_commit(
        self,
    ) -> None:
        account = self._create_account()
        client = self._login_client(account)
        try:
            client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611091"),
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-rollback.pdf",
                },
            )
        finally:
            client.__exit__(None, None, None)

        operational_service = OperationalService(
            PostgresOperationalRepository(self.cluster.dsn),
            notification_repository=PostgresNotificationRepository(self.cluster.dsn),
            audit_service=AuditService(self.audit_repository),
        )
        service_with_missing_transactional_writer = CertificateMetadataService(
            repository=self.academic_repository,
            evidence_storage=self.app.state.evidence_storage,
            max_upload_bytes=2_000_000,
            operational_service=operational_service,
            audit_service=AuditService(self.audit_repository),
            current_capability_repository=self.app.state.privilege_repository,
            current_account_repository=self.repository,
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            counts_before = connection.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM sgi_submitted_certificates),
                    (SELECT COUNT(*) FROM sgi_audit_events),
                    (SELECT COUNT(*) FROM sgi_notification_outbox),
                    (SELECT COUNT(*) FROM sgi_task_queue)
                """
            ).fetchone()

        with self.assertRaisesRegex(
            RuntimeError,
            "Transactional operational writer is not configured",
        ):
            service_with_missing_transactional_writer.submit_certificate_for_student(
                account,
                metadata_id=metadata_id,
            )

        with psycopg.connect(self.cluster.dsn) as connection:
            counts_after = connection.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM sgi_submitted_certificates),
                    (SELECT COUNT(*) FROM sgi_audit_events),
                    (SELECT COUNT(*) FROM sgi_notification_outbox),
                    (SELECT COUNT(*) FROM sgi_task_queue)
                """
            ).fetchone()
        self.assertEqual(counts_after, counts_before)

    def test_submission_commit_survives_delivery_failure_as_reconcilable_pending(
        self,
    ) -> None:
        class FailingNotificationRepository:
            def save_notification_event(self, event):
                raise RuntimeError("controlled post-commit delivery failure")

        account = self._create_account()
        client = self._login_client(account)
        try:
            client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611092"),
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-pendente.pdf",
                },
            )
            failing_operational_service = OperationalService(
                self.app.state.operational_repository,
                notification_repository=FailingNotificationRepository(),
                audit_service=self.app.state.audit_service,
            )
            self.app.state.certificate_metadata_service = CertificateMetadataService(
                repository=self.app.state.academic_repository,
                evidence_storage=self.app.state.evidence_storage,
                max_upload_bytes=2_000_000,
                operational_service=failing_operational_service,
                audit_service=self.app.state.audit_service,
                current_capability_repository=self.app.state.privilege_repository,
                current_account_repository=self.repository,
            )
            submit_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": upload_response.headers["etag"]},
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(submit_response.status_code, 200, submit_response.text)
        certificate_id = submit_response.json()["certificate_id"]
        with psycopg.connect(self.cluster.dsn) as connection:
            persisted = connection.execute(
                """
                SELECT
                    submitted.docente_status,
                    audit.result,
                    outbox.status,
                    outbox.attempt_count,
                    task.status,
                    task.attempt_count
                FROM sgi_submitted_certificates AS submitted
                INNER JOIN sgi_audit_events AS audit
                  ON audit.entity_id = submitted.certificate_id
                 AND audit.action_type = 'CERTIFICATE_SUBMITTED'
                INNER JOIN sgi_notification_outbox AS outbox
                  ON outbox.related_entity_id = submitted.certificate_id
                 AND outbox.recipient_user_id = submitted.user_id
                INNER JOIN sgi_task_queue AS task
                  ON task.metadata->>'outbox_id' = outbox.outbox_id
                WHERE submitted.certificate_id = %s
                """,
                (certificate_id,),
            ).fetchone()
        self.assertEqual(
            persisted,
            ("SUBMETIDO", "SUBMETIDO", "PENDING", 1, "RETRY_SCHEDULED", 1),
        )

    def test_student_lists_only_own_submitted_certificates_without_internal_fields(
        self,
    ) -> None:
        owner = self._create_account()
        other_student = self._create_account()

        owner_client = self._login_client(owner)
        try:
            owner_client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611013"),
            )
            owner_create = owner_client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            owner_metadata = owner_create.json()["metadata_id"]
            owner_upload = owner_client.post(
                f"/academic/certificate-metadata/{owner_metadata}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-proprio.pdf",
                },
            )
            owner_client.post(
                f"/academic/certificate-metadata/{owner_metadata}/submit",
                headers={"If-Match": owner_upload.headers["etag"]},
            )
        finally:
            owner_client.__exit__(None, None, None)

        other_client = self._login_client(other_student)
        try:
            other_client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611014"),
            )
            other_create = other_client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "activity_title": "Atividade de outro aluno",
                },
            )
            other_metadata = other_create.json()["metadata_id"]
            other_upload = other_client.post(
                f"/academic/certificate-metadata/{other_metadata}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-outro.pdf",
                },
            )
            other_client.post(
                f"/academic/certificate-metadata/{other_metadata}/submit",
                headers={"If-Match": other_upload.headers["etag"]},
            )
        finally:
            other_client.__exit__(None, None, None)

        client = self._login_client(owner)
        try:
            response = client.get("/academic/certificates")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload), 1)
        self.assertIn("certificate_id", payload[0])
        self.assertNotIn("metadata_id", payload[0])
        self.assertNotIn("file_id", payload[0])
        self.assertNotIn("course_id", payload[0])
        self.assertNotIn("grade_id", payload[0])
        self.assertEqual(payload[0]["activity_title"], "Semana Acadêmica de Computação")
        self.assertEqual(payload[0]["responsible_institution"], "Instituto de Computação")
        self.assertEqual(payload[0]["realization_month"], 4)
        self.assertEqual(payload[0]["realization_year"], 2026)
        self.assertEqual(payload[0]["proof_type"], "Certificado digital")
        self.assertEqual(payload[0]["original_filename"], "certificado-proprio.pdf")
        self.assertEqual(len(payload[0]["files"]), 1)
        self.assertEqual(payload[0]["files"][0]["position"], 1)
        self.assertEqual(
            payload[0]["files"][0]["original_filename"],
            "certificado-proprio.pdf",
        )
        self.assertEqual(payload[0]["docente_status"], "SUBMETIDO")
        self.assertEqual(
            payload[0]["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )
        serialized = str(payload).lower()
        self.assertNotIn(owner_metadata.lower(), serialized)
        self.assertNotIn("metadata_id", serialized)
        self.assertNotIn("course_id", serialized)
        self.assertNotIn("grade_id", serialized)
        self.assertNotIn("user_id", serialized)
        self.assertNotIn("profile_id", serialized)
        self.assertNotIn("storage_path", serialized)
        self.assertNotIn("certificado-outro", serialized)
        self.assertNotIn("atividade de outro aluno", serialized)

    def test_student_certificate_list_requires_join_ownership_consistency(
        self,
    ) -> None:
        owner = self._create_account()
        other_student = self._create_account()

        owner_client = self._login_client(owner)
        try:
            owner_client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611015"),
            )
            owner_create = owner_client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            owner_metadata = owner_create.json()["metadata_id"]
            owner_upload = owner_client.post(
                f"/academic/certificate-metadata/{owner_metadata}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-proprio.pdf",
                },
            )
            owner_client.post(
                f"/academic/certificate-metadata/{owner_metadata}/submit",
                headers={"If-Match": owner_upload.headers["etag"]},
            )
        finally:
            owner_client.__exit__(None, None, None)

        other_client = self._login_client(other_student)
        try:
            other_client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611016"),
            )
            other_metadata = other_client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "activity_title": "Atividade inconsistente de outro aluno",
                },
            ).json()["metadata_id"]
            other_file = other_client.post(
                f"/academic/certificate-metadata/{other_metadata}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-inconsistente.pdf",
                },
            ).json()["file_id"]
        finally:
            other_client.__exit__(None, None, None)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_submitted_certificates
                    SET metadata_id = %s, file_id = %s
                    WHERE user_id = %s
                    """,
                    (other_metadata, other_file, owner.user_id),
                )
            connection.commit()

        client = self._login_client(owner)
        try:
            response = client.get("/academic/certificates")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_student_certificate_list_ignores_legacy_acex_records(self) -> None:
        account = self._create_account()
        legacy_category_id = f"LEGACY_ACEX_{uuid4().hex}"

        client = self._login_client(account)
        try:
            client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611017"),
            )
            ac_create = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            ac_metadata = ac_create.json()["metadata_id"]
            ac_upload = client.post(
                f"/academic/certificate-metadata/{ac_metadata}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-ac.pdf",
                },
            )
            ac_submission_response = client.post(
                f"/academic/certificate-metadata/{ac_metadata}/submit",
                headers={"If-Match": ac_upload.headers["etag"]},
            )

            legacy_metadata = client.post(
                "/academic/certificate-metadata",
                json={
                    **self._metadata_payload(),
                    "activity_title": "Atividade ACEX legada",
                },
            ).json()["metadata_id"]
            legacy_file = client.post(
                f"/academic/certificate-metadata/{legacy_metadata}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado-acex-legado.pdf",
                },
            ).json()["file_id"]
        finally:
            client.__exit__(None, None, None)

        legacy_certificate_id = f"cert-legado-acex-{uuid4().hex}"
        legacy_revision_id = f"revision-legado-acex-{uuid4().hex}"
        legacy_submitted_at = datetime.now(UTC)
        ac_submission = ac_submission_response.json()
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
                        %s,
                        'Categoria ACEX legada',
                        'ACEX',
                        'Categoria técnica inativa para regressão de legado.',
                        FALSE,
                        FALSE,
                        NOW(),
                        NOW()
                    )
                    """,
                    (legacy_category_id,),
                )
                cursor.execute(
                    """
                    UPDATE sgi_certificate_metadata_drafts
                    SET category_id = %s, category_nature = 'ACEX'
                    WHERE metadata_id = %s
                    """,
                    (legacy_category_id, legacy_metadata),
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_certificate_revisions (
                        revision_id, certificate_id, revision_number, metadata_id,
                        file_id, author_user_id, user_id, profile_id, course_id,
                        grade_id, activity_title, category_id, category_nature,
                        subtype, declared_hours, realization_month, realization_year,
                        reference_semester, responsible_institution, proof_type,
                        project_condition, project_name, scholarship_condition,
                        unit_count, potential_hours, potential_rule,
                        original_filename, storage_reference, content_hash_algorithm,
                        content_hash, file_extension, file_size_bytes, file_mime_type,
                        file_uploaded_at, academic_rule_version_id,
                        academic_rule_checksum, academic_calculation_snapshot,
                        document_date, deadline_policy_id, deadline_policy_version,
                        deadline_months, deadline_date, submitted_outside_deadline,
                        late_submission_justification, submitted_at
                    )
                    SELECT
                        %s, %s, 1, draft.metadata_id, file_reference.file_id,
                        draft.user_id, draft.user_id, draft.profile_id,
                        draft.course_id, draft.grade_id, draft.activity_title,
                        draft.category_id, draft.category_nature, draft.subtype,
                        draft.declared_hours, draft.realization_month,
                        draft.realization_year, draft.reference_semester,
                        draft.responsible_institution, draft.proof_type,
                        draft.project_condition, draft.project_name,
                        draft.scholarship_condition, draft.unit_count,
                        draft.potential_hours, COALESCE(draft.potential_rule, ''),
                        file_reference.original_filename,
                        file_reference.storage_reference,
                        file_reference.content_hash_algorithm,
                        file_reference.content_hash, file_reference.extension,
                        file_reference.size_bytes, file_reference.mime_type,
                        file_reference.uploaded_at, %s, %s, %s,
                        NULL, NULL, NULL, NULL, NULL, NULL, NULL, %s
                    FROM sgi_certificate_metadata_drafts AS draft
                    INNER JOIN sgi_certificate_file_references AS file_reference
                      ON file_reference.file_id = %s
                     AND file_reference.metadata_id = draft.metadata_id
                     AND file_reference.user_id = draft.user_id
                    WHERE draft.metadata_id = %s
                    """,
                    (
                        legacy_revision_id,
                        legacy_certificate_id,
                        ac_submission["academic_rule_version_id"],
                        ac_submission["academic_rule_checksum"],
                        Jsonb(ac_submission["academic_calculation_snapshot"]),
                        legacy_submitted_at,
                        legacy_file,
                        legacy_metadata,
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_submitted_certificates (
                        certificate_id,
                        metadata_id,
                        file_id,
                        user_id,
                        profile_id,
                        course_id,
                        grade_id,
                        docente_status,
                        institutional_status,
                        homologated_hours,
                        submitted_at,
                        current_revision_id,
                        current_revision_number,
                        snapshot_activity_title,
                        snapshot_category_id,
                        snapshot_category_nature,
                        snapshot_subtype,
                        snapshot_declared_hours,
                        snapshot_realization_month,
                        snapshot_realization_year,
                        snapshot_reference_semester,
                        snapshot_responsible_institution,
                        snapshot_proof_type,
                        snapshot_project_condition,
                        snapshot_project_name,
                        snapshot_scholarship_condition,
                        academic_rule_version_id,
                        academic_rule_checksum,
                        academic_calculation_snapshot,
                        submitted_outside_deadline
                    )
                    SELECT
                        %s,
                        draft.metadata_id,
                        %s,
                        draft.user_id,
                        draft.profile_id,
                        draft.course_id,
                        draft.grade_id,
                        'SUBMETIDO',
                        'SEM_ENCAMINHAMENTO_INSTITUCIONAL',
                        0,
                        %s,
                        %s,
                        1,
                        draft.activity_title,
                        draft.category_id,
                        draft.category_nature,
                        draft.subtype,
                        draft.declared_hours,
                        draft.realization_month,
                        draft.realization_year,
                        draft.reference_semester,
                        draft.responsible_institution,
                        draft.proof_type,
                        draft.project_condition,
                        draft.project_name,
                        draft.scholarship_condition,
                        %s,
                        %s,
                        %s,
                        NULL
                    FROM sgi_certificate_metadata_drafts AS draft
                    WHERE draft.metadata_id = %s
                    """,
                    (
                        legacy_certificate_id,
                        legacy_file,
                        legacy_submitted_at,
                        legacy_revision_id,
                        ac_submission["academic_rule_version_id"],
                        ac_submission["academic_rule_checksum"],
                        Jsonb(ac_submission["academic_calculation_snapshot"]),
                        legacy_metadata,
                    ),
                )
            connection.commit()

        client = self._login_client(account)
        try:
            response = client.get("/academic/certificates")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["category_nature"], "AC")
        self.assertEqual(payload[0]["activity_title"], "Semana Acadêmica de Computação")
        serialized = str(payload).lower()
        self.assertNotIn("acex", serialized)
        self.assertNotIn("certificado-acex-legado", serialized)
        self.assertNotIn("atividade acex legada", serialized)

    def test_list_submitted_certificates_empty_authentication_and_non_student(
        self,
    ) -> None:
        account = self._create_account()
        client = self._login_client(account)
        try:
            empty_response = client.get("/academic/certificates")
        finally:
            client.__exit__(None, None, None)

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.get(
                "/academic/certificates",
            )

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        validator_client = self._login_client(validator)
        try:
            validator_response = validator_client.get("/academic/certificates")
        finally:
            validator_client.__exit__(None, None, None)

        self.assertEqual(empty_response.status_code, 200)
        self.assertEqual(empty_response.json(), [])
        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(validator_response.status_code, 403)

    def test_submit_rejects_missing_file_duplicate_and_other_student(self) -> None:
        owner = self._create_account()
        other_student = self._create_account()

        owner_client = self._login_client(owner)
        try:
            profile_response = owner_client.put(
                "/academic/profile",
                json=self._profile_payload(enrollment="202611012"),
            )
            create_response = owner_client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(),
            )
            metadata_id = create_response.json()["metadata_id"]
            default_if_match = owner_client.headers.pop("If-Match")
            missing_precondition_response = owner_client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
            )
            owner_client.headers["If-Match"] = default_if_match
            missing_file_response = owner_client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": create_response.headers["etag"]},
            )
            upload_response = owner_client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "certificado.pdf",
                },
            )
            first_submit = owner_client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": upload_response.headers["etag"]},
            )
            self.assertEqual(first_submit.status_code, 200, first_submit.text)
            self.assertIn("certificate_id", first_submit.json())
            self.assertIn("etag", first_submit.headers)
            self.assertEqual(first_submit.headers["etag"], '"3"')
            stale_submit = owner_client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": create_response.headers["etag"]},
            )
            duplicate_submit = owner_client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": first_submit.headers["etag"]},
            )
        finally:
            owner_client.__exit__(None, None, None)

        other_client = self._login_client(other_student)
        try:
            other_response = other_client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": first_submit.headers["etag"]},
            )
            unknown_response = other_client.post(
                f"/academic/certificate-metadata/{uuid4()}/submit",
                headers={"If-Match": first_submit.headers["etag"]},
            )
        finally:
            other_client.__exit__(None, None, None)

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
            )

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(missing_precondition_response.status_code, 428)
        self.assertEqual(
            missing_precondition_response.json()["detail"]["code"],
            "PRECONDITION_REQUIRED",
        )
        self.assertEqual(missing_file_response.status_code, 400)
        self.assertIn("um a cinco arquivos", missing_file_response.json()["detail"])
        self.assertEqual(upload_response.status_code, 201)
        self.assertEqual(first_submit.status_code, 200)
        self.assertEqual(stale_submit.status_code, 412)
        self.assertEqual(stale_submit.json()["detail"]["code"], "VERSION_CONFLICT")
        self.assertEqual(duplicate_submit.status_code, 409)
        self.assertIn("não permite reenvio", duplicate_submit.json()["detail"])
        self.assertEqual(other_response.status_code, 404)
        self.assertEqual(unknown_response.status_code, other_response.status_code)
        self.assertEqual(unknown_response.json(), other_response.json())
        self.assertEqual(unauthenticated_response.status_code, 401)
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT detail
                    FROM sgi_audit_events
                    WHERE actor_user_id = %s
                      AND action_type = 'STUDENT_CERTIFICATE_ACCESS_DENIED'
                      AND detail LIKE '%%operation=CERTIFICATE_SUBMIT%%'
                    ORDER BY occurred_at
                    """,
                    (other_student.user_id,),
                )
                denied_audits = [row[0] for row in cursor.fetchall()]

        self.assertEqual(len(denied_audits), 2)
        self.assertTrue(all("result=DENIED" in detail for detail in denied_audits))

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


if __name__ == "__main__":
    unittest.main()
