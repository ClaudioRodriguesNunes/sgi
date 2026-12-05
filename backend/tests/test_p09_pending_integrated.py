from __future__ import annotations

import json
import hashlib
import os
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.settings import get_report_artifact_dir
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.app.worker import build_worker_service
from backend.tests.identity_test_support import retain_active_capabilities
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


def _evidence_dir() -> Path | None:
    value = os.getenv("P09_EVIDENCE_DIR")
    if not value:
        return None
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_evidence(name: str, value: object) -> None:
    path = _evidence_dir()
    if path is None:
        return
    (path / name).write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


class P09LifecycleConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def test_p09_r02_real_concurrent_approval_and_activation(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        from backend.tests.test_academic_grade_succession_api import AcademicGradeSuccessionApiTests

        fixture = AcademicGradeSuccessionApiTests(
            "test_lifecycle_separates_submission_approval_activation_and_inactivation_authority"
        )
        fixture.cluster = self.cluster
        fixture.setUp()
        admin_client = None
        validator_client = None
        try:
            source = fixture._insert_grade(name="P09 origem concorrente")
            target = fixture._insert_grade(name="P09 destino concorrente")
            fixture._delegate_validator()
            admin_client = fixture._logged_client(fixture.manager)
            created = admin_client.post(
                fixture._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-01-01",
                    "source_reference": "P09 concorrência real",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            succession_id = created.json()["succession_id"]
            submitted = admin_client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/submit",
                json={"expected_state_version": 1},
            )
            self.assertEqual(submitted.status_code, 200, submitted.text)
            self.assertEqual(submitted.json()["state"], "SUBMITTED")
            validator_client = fixture._logged_client(fixture.validator)
            release = threading.Barrier(2)

            def invoke(label: str, client: TestClient, path: str) -> dict[str, object]:
                release.wait(timeout=10)
                started = datetime.now(UTC)
                response = client.post(path, json={"expected_state_version": 2})
                finished = datetime.now(UTC)
                return {
                    "operation": label,
                    "started_at": started.isoformat(),
                    "finished_at": finished.isoformat(),
                    "status_code": response.status_code,
                    "response": response.json(),
                }

            admin_path = (
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/"
                f"successions/{succession_id}/approve"
            )
            validator_path = (
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/"
                f"successions/{succession_id}/activate"
            )
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(invoke, "ADMIN_APPROVE", admin_client, admin_path),
                    pool.submit(invoke, "VALIDATOR_ACTIVATE", validator_client, validator_path),
                ]
                results = [future.result(timeout=30) for future in futures]

            starts = [datetime.fromisoformat(item["started_at"]) for item in results]
            finishes = [datetime.fromisoformat(item["finished_at"]) for item in results]
            self.assertLess(max(starts), min(finishes), "as operações não se sobrepuseram temporalmente")
            self.assertEqual(sorted(item["status_code"] for item in results), [200, 412])

            with psycopg.connect(self.cluster.dsn) as connection:
                persisted = connection.execute(
                    """
                    SELECT state, active, state_version, approved_by
                    FROM sgi_curriculum_grade_successions
                    WHERE succession_id=%s
                    """,
                    (succession_id,),
                ).fetchone()
                events = connection.execute(
                    """
                    SELECT event_type, previous_state, new_state, state_version, snapshot->>'active'
                    FROM sgi_curriculum_grade_succession_events
                    WHERE succession_id=%s ORDER BY state_version
                    """,
                    (succession_id,),
                ).fetchall()
                audits = connection.execute(
                    """
                    SELECT action_type, result FROM sgi_audit_events
                    WHERE entity_id=%s
                      AND action_type LIKE 'ACADEMIC_GRADE_SUCCESSION_%%'
                    ORDER BY occurred_at, event_id
                    """,
                    (succession_id,),
                ).fetchall()
            self.assertIn(persisted[0], {"SUBMITTED", "APPROVED"})
            self.assertEqual(persisted[2], 3)
            self.assertEqual(len(events), 3)
            self.assertEqual([row[3] for row in events], [1, 2, 3])
            self.assertEqual(len(audits), 3)
            successful = next(item for item in results if item["status_code"] == 200)
            if successful["operation"] == "VALIDATOR_ACTIVATE":
                self.assertEqual(persisted[:3], ("APPROVED", True, 3))
                self.assertEqual(events[-1][0:3], ("APPROVED", "SUBMITTED", "APPROVED"))
            else:
                self.assertEqual(persisted[:3], ("SUBMITTED", False, 3))
                self.assertEqual(events[-1][0:3], ("APPROVED", "SUBMITTED", "SUBMITTED"))
            _write_evidence(
                "P09-R02-concurrency.json",
                {
                    "initial_state": {"state": "SUBMITTED", "active": False, "state_version": 2},
                    "operations": results,
                    "final_state": persisted,
                    "events": events,
                    "audit_events": audits,
                    "overlap_proven": True,
                },
            )
        finally:
            if validator_client is not None:
                validator_client.__exit__(None, None, None)
            if admin_client is not None:
                admin_client.__exit__(None, None, None)
            fixture.tearDown()


class P09InstitutionalHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def test_p09_r01_administrator_reads_complete_history_read_only(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        from backend.tests.test_validator_certificate_detail_api import ValidatorCertificateDetailApiTests

        fixture = ValidatorCertificateDetailApiTests(
            "test_administrator_certificate_detail_is_read_only_and_revocable"
        )
        fixture.cluster = self.cluster
        fixture.setUp()
        try:
            course_id, grade_id = fixture._insert_course_with_grade()
            flow = fixture._create_certificate_flow(
                course_id=course_id,
                grade_id=grade_id,
                title="P09 histórico institucional",
                student_name="P09 Aluna Sintética",
                enrollment="P09-MAT-001",
            )
            certificate_id = flow["submission"]["certificate_id"]
            validator = fixture._create_account(profile=UserProfile.VALIDADOR, name="P09 Validadora")
            fixture._assign_validator_course(validator, course_id)
            validator_client = fixture._login_client(validator)
            try:
                decisions = [
                    ("VALIDADO_PARCIAL", 6, "P09 decisão parcial"),
                    ("DEVOLVIDO_PARA_CORRECAO", None, "P09 decisão para correção"),
                    ("VALIDADO", None, "P09 decisão final"),
                ]
                decision_responses = []
                for decision, hours, justification in decisions:
                    payload = {"decision": decision, "justification": justification}
                    if hours is not None:
                        payload["homologated_hours"] = hours
                    response = validator_client.post(
                        f"/academic/validator-certificates/{certificate_id}/decision",
                        json=payload,
                    )
                    decision_responses.append({"status_code": response.status_code, "body": response.json()})
            finally:
                validator_client.__exit__(None, None, None)

            administrator = fixture._create_account(
                profile=UserProfile.ADMINISTRADOR,
                name="P09 Administrador",
                capabilities=(Capability.VIEW_OPERATIONAL_REPORTS,),
            )
            admin_client = fixture._login_client(administrator)
            try:
                detail_response = admin_client.get(
                    f"/academic/validator-certificates/{certificate_id}"
                )
                file_response = admin_client.get(
                    f"/academic/validator-certificates/{certificate_id}/file"
                )
                decision_response = admin_client.post(
                    f"/academic/validator-certificates/{certificate_id}/decision",
                    json={"decision": "VALIDADO", "justification": "P09 mutação indevida"},
                )
                institutional_write = admin_client.post(
                    f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                    json={"protocol_reference": "P09-NEGADO"},
                )
            finally:
                admin_client.__exit__(None, None, None)

            _write_evidence("P09-R01-decision-responses.json", decision_responses)
            self.assertEqual([item["status_code"] for item in decision_responses], [200, 200, 200])
            self.assertEqual(detail_response.status_code, 200, detail_response.text)
            payload = detail_response.json()
            self.assertEqual(payload["student_name"], "P09 Aluna Sintética")
            self.assertEqual(payload["student_enrollment"], "P09-MAT-001")
            self.assertEqual(payload["docente_status"], "VALIDADO")
            self.assertEqual(len(payload["decision_history"]), 3)
            self.assertEqual(payload["decision_history"][0]["reason"], "P09 decisão final")
            self.assertEqual(payload["decision_history"][1]["reason"], "P09 decisão para correção")
            self.assertEqual(payload["decision_history"][2]["reason"], "P09 decisão parcial")
            self.assertIn("institutional_status", payload)
            serialized = json.dumps(payload, ensure_ascii=False).lower()
            for forbidden in ("storage_path", "storage_reference", "url", "%pdf", "file_id", "user_id"):
                self.assertNotIn(forbidden, serialized)
            self.assertEqual(file_response.status_code, 403)
            self.assertEqual(decision_response.status_code, 403)
            self.assertEqual(institutional_write.status_code, 403)
            _write_evidence(
                "P09-R01-administrator-history.json",
                {
                    "certificate_id": certificate_id,
                    "administrator_capabilities": [Capability.VIEW_OPERATIONAL_REPORTS.value],
                    "detail": payload,
                    "negative_controls": {
                        "file": file_response.status_code,
                        "decision": decision_response.status_code,
                        "institutional_write": institutional_write.status_code,
                    },
                },
            )
        finally:
            fixture.tearDown()


class P09ExportReauthorizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.artifact_dir = Path(tempfile.mkdtemp(prefix="sgi_p09_export_"))
        self._old_artifact_dir = os.environ.get("SGI_REPORT_ARTIFACT_DIR")
        os.environ["SGI_REPORT_ARTIFACT_DIR"] = str(self.artifact_dir)
        from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
        from backend.app.infrastructure.repositories import PostgresUserAccountRepository

        audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.accounts = PostgresUserAccountRepository(self.cluster.dsn, audit_event_writer=audit_repository)
        self.identity = LocalIdentityService(
            repository=self.accounts,
            audit_service=AuditService(repository=audit_repository),
        )
        self.password = "P09-Export-Password-123!"
        self.validator = self.identity.create_local_identity(
            CreateLocalIdentityCommand(
                name="P09 Validador Exportação",
                email=f"p09-export-{uuid4().hex}@example.org",
                plain_password=self.password,
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.VIEW_OPERATIONAL_REPORTS, Capability.EXPORT_DATA),
        )
        retain_active_capabilities(
            self.cluster.dsn,
            self.validator,
            (Capability.VIEW_OPERATIONAL_REPORTS.value, Capability.EXPORT_DATA.value),
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            now = datetime.now(UTC)
            connection.execute(
                """
                INSERT INTO sgi_validator_courses
                (assignment_id,user_id,course_id,can_parameterize_rules,active,created_at,updated_at,valid_from,valid_to)
                VALUES (%s,%s,%s,FALSE,TRUE,%s,%s,%s,NULL)
                """,
                (str(uuid4()), self.validator.user_id, "curso-ciencia-computacao", now, now, now),
            )
            connection.commit()
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"p09-export-{uuid4().hex}",
            report_artifact_dir=self.artifact_dir,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.artifact_dir, ignore_errors=True)
        if self._old_artifact_dir is None:
            os.environ.pop("SGI_REPORT_ARTIFACT_DIR", None)
        else:
            os.environ["SGI_REPORT_ARTIFACT_DIR"] = self._old_artifact_dir

    def _client(self) -> TestClient:
        client = TestClient(self.app)
        client.__enter__()
        response = client.post(
            "/auth/login",
            json={"email": self.validator.email, "plain_password": self.password},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return client

    def _create_export(self, client: TestClient, key: str) -> str:
        response = client.post(
            "/academic/reports/exports",
            headers={"Idempotency-Key": key},
            json={
                "report_type": "PENDING_VALIDATION",
                "filters": {"course_id": "curso-ciencia-computacao"},
            },
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["task"]["task_id"]

    def _run_worker_once(self) -> None:
        worker = build_worker_service(database_dsn=self.cluster.dsn)
        self.assertEqual(worker.run_worker_cycle(worker_id=f"p09-{uuid4()}"), 1)

    def _state(self, task_id: str) -> dict[str, object]:
        with psycopg.connect(self.cluster.dsn) as connection:
            row = connection.execute(
                """
                SELECT task.status, task.result_kind, export.export_id,
                       export.object_reference, export.logical_filename, export.sha256, export.size_bytes,
                       export.expires_at
                FROM sgi_task_queue task
                JOIN sgi_report_exports export ON export.task_id=task.task_id
                WHERE task.task_id=%s
                """,
                (task_id,),
            ).fetchone()
        self.assertIsNotNone(row)
        return {
            "status": row[0],
            "result_kind": row[1],
            "export_id": row[2],
            "object_reference": row[3],
            "logical_filename": row[4],
            "sha256": row[5],
            "size_bytes": row[6],
            "expires_at": row[7],
        }

    def _artifact_state(self, state: dict[str, object]) -> dict[str, object]:
        reference = str(state["object_reference"])
        token = reference.rsplit("_", 1)[1]
        path = self.artifact_dir / "objects" / "export" / token[:2] / f"{token}.bin"
        content = path.read_bytes()
        return {
            "reference": reference,
            "exists": path.is_file(),
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    def _set_capability(self, capability: Capability, *, active: bool) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                UPDATE sgi_user_capability_grants
                SET active=FALSE, revoked_at=NOW(), updated_at=NOW()
                WHERE user_id=%s AND capability=%s
                """,
                (self.validator.user_id, capability.value),
            )
            if active:
                connection.execute(
                    """
                    UPDATE sgi_user_capability_grants
                    SET active=TRUE, revoked_at=NULL, updated_at=NOW()
                    WHERE user_id=%s AND capability=%s
                    """,
                    (self.validator.user_id, capability.value),
                )
            connection.commit()

    def _revoke_delegation(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                UPDATE sgi_validator_courses
                SET active=FALSE, valid_to=NOW(), updated_at=NOW()
                WHERE user_id=%s AND course_id='curso-ciencia-computacao'
                """,
                (self.validator.user_id,),
            )
            connection.commit()

    def _assert_blocked_after_change(
        self,
        client: TestClient,
        task_id: str,
        before: dict[str, object],
        *,
        cause: str,
    ) -> dict[str, object]:
        operational_after = client.get(f"/operational/tasks/{task_id}")
        download_after = client.get(f"/academic/reports/exports/{task_id}/download")
        self.assertEqual(operational_after.status_code, 404, operational_after.text)
        self.assertEqual(download_after.status_code, 404, download_after.text)
        self.assertEqual(operational_after.json()["detail"]["code"], "RESOURCE_NOT_FOUND")
        self.assertEqual(download_after.json()["detail"]["code"], "RESOURCE_NOT_FOUND")
        after = self._state(task_id)
        physical = self._artifact_state(after)
        self.assertEqual(after["status"], "SUCCEEDED")
        self.assertEqual(after["object_reference"], before["object_reference"])
        self.assertEqual(after["logical_filename"], before["logical_filename"])
        self.assertEqual(after["sha256"], before["sha256"])
        self.assertEqual(after["size_bytes"], before["size_bytes"])
        self.assertTrue(physical["exists"])
        self.assertEqual(physical["size_bytes"], before["size_bytes"])
        self.assertEqual(physical["sha256"], before["sha256"])
        return {
            "cause": cause,
            "operational": operational_after.json(),
            "download": download_after.json(),
            "after": after,
            "physical_artifact_after": physical,
        }

    def test_p09_d01_isolated_export_revocation_blocks_existing_result(self) -> None:
        client = self._client()
        try:
            task_id = self._create_export(client, f"p09-d01-{uuid4()}")
            self._run_worker_once()
            before = self._state(task_id)
            self.assertEqual(before["status"], "SUCCEEDED")
            self.assertGreater(before["size_bytes"], 0)
            operational_before = client.get(f"/operational/tasks/{task_id}")
            download_before = client.get(f"/academic/reports/exports/{task_id}/download")
            self.assertEqual(operational_before.status_code, 200, operational_before.text)
            self.assertEqual(download_before.status_code, 200, download_before.text)
            self._set_capability(Capability.EXPORT_DATA, active=False)
            with psycopg.connect(self.cluster.dsn) as connection:
                grants = connection.execute(
                    "SELECT capability FROM sgi_user_capability_grants WHERE user_id=%s AND active ORDER BY capability",
                    (self.validator.user_id,),
                ).fetchall()
            self.assertEqual([row[0] for row in grants], [Capability.VIEW_OPERATIONAL_REPORTS.value])
            blocked = self._assert_blocked_after_change(
                client, task_id, before, cause="EXPORT_DATA_REVOKED_VIEW_OPERATIONAL_REPORTS_PRESERVED"
            )
            _write_evidence("P09-R01-export-capability-revocation.json", {
                "scenario": "D01",
                "task_id": task_id,
                "before": {"operational": operational_before.json(), "download_status": download_before.status_code},
                "authorization_change": "EXPORT_DATA revoked; VIEW_OPERATIONAL_REPORTS preserved",
                "blocked": blocked,
            })
        finally:
            client.__exit__(None, None, None)

    def test_p09_d02_isolated_view_revocation_blocks_existing_result(self) -> None:
        client = self._client()
        try:
            task_id = self._create_export(client, f"p09-d02-{uuid4()}")
            self._run_worker_once()
            before = self._state(task_id)
            self.assertEqual(client.get(f"/operational/tasks/{task_id}").status_code, 200)
            self.assertEqual(client.get(f"/academic/reports/exports/{task_id}/download").status_code, 200)
            self._set_capability(Capability.VIEW_OPERATIONAL_REPORTS, active=False)
            with psycopg.connect(self.cluster.dsn) as connection:
                grants = connection.execute(
                    "SELECT capability FROM sgi_user_capability_grants WHERE user_id=%s AND active ORDER BY capability",
                    (self.validator.user_id,),
                ).fetchall()
            self.assertEqual([row[0] for row in grants], [Capability.EXPORT_DATA.value])
            blocked = self._assert_blocked_after_change(
                client, task_id, before, cause="VIEW_OPERATIONAL_REPORTS_REVOKED_EXPORT_DATA_PRESERVED"
            )
            _write_evidence("P09-D02-view-revocation.json", {"scenario": "D02", "task_id": task_id, "before": before, "blocked": blocked})
        finally:
            client.__exit__(None, None, None)

    def test_p09_d03_revoked_validator_delegation_blocks_existing_result(self) -> None:
        client = self._client()
        try:
            revoked_task = self._create_export(client, f"p09-d03-{uuid4()}")
            self._run_worker_once()
            revoked_before = self._state(revoked_task)
            self.assertEqual(revoked_before["status"], "SUCCEEDED")
            self.assertEqual(client.get(f"/academic/reports/exports/{revoked_task}/download").status_code, 200)
            self._revoke_delegation()
            with psycopg.connect(self.cluster.dsn) as connection:
                delegation = connection.execute(
                    "SELECT active, valid_to FROM sgi_validator_courses WHERE user_id=%s AND course_id='curso-ciencia-computacao'",
                    (self.validator.user_id,),
                ).fetchone()
            self.assertEqual(delegation[0], False)
            blocked = self._assert_blocked_after_change(
                client, revoked_task, revoked_before, cause="VALIDATOR_DELEGATION_REVOKED"
            )
            _write_evidence("P09-D03-delegation-revocation.json", {"scenario": "D03", "task_id": revoked_task, "before": revoked_before, "delegation": delegation, "blocked": blocked})
        finally:
            client.__exit__(None, None, None)

    def test_p09_d04_expired_validator_delegation_blocks_existing_result_without_revocation(self) -> None:
        client = self._client()
        try:
            task_id = self._create_export(client, f"p09-d04-{uuid4()}")
            self._run_worker_once()
            before = self._state(task_id)
            self.assertEqual(client.get(f"/academic/reports/exports/{task_id}/download").status_code, 200)
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    "UPDATE sgi_validator_courses SET valid_to=NOW() - INTERVAL '1 second', updated_at=NOW() - INTERVAL '2 seconds' WHERE user_id=%s AND course_id='curso-ciencia-computacao'",
                    (self.validator.user_id,),
                )
                connection.commit()
                delegation = connection.execute(
                    "SELECT active, valid_to FROM sgi_validator_courses WHERE user_id=%s AND course_id='curso-ciencia-computacao'",
                    (self.validator.user_id,),
                ).fetchone()
            self.assertEqual(delegation[0], True)
            self.assertLess(delegation[1], datetime.now(UTC))
            blocked = self._assert_blocked_after_change(
                client, task_id, before, cause="VALIDATOR_DELEGATION_EXPIRED_WITHOUT_ADMIN_REVOCATION"
            )
            _write_evidence("P09-D04-delegation-expiration.json", {"scenario": "D04", "task_id": task_id, "before": before, "delegation": delegation, "blocked": blocked})
        finally:
            client.__exit__(None, None, None)

    def test_p09_d05_other_valid_delegation_is_insufficient_for_original_scope(self) -> None:
        client = self._client()
        try:
            other_course_id = f"curso-p09-outro-{uuid4().hex}"
            with psycopg.connect(self.cluster.dsn) as connection:
                now = datetime.now(UTC)
                connection.execute(
                    "INSERT INTO sgi_courses (course_id,name,code,active,created_at,updated_at) VALUES (%s,%s,%s,TRUE,%s,%s)",
                    (other_course_id, "Curso P09 escopo alternativo", f"P09-{uuid4().hex[:8]}", now, now),
                )
                connection.execute(
                    """
                    INSERT INTO sgi_validator_courses
                    (assignment_id,user_id,course_id,can_parameterize_rules,active,created_at,updated_at,valid_from,valid_to)
                    VALUES (%s,%s,%s,FALSE,TRUE,%s,%s,%s,NULL)
                    """,
                    (str(uuid4()), self.validator.user_id, other_course_id, now, now, now),
                )
                connection.commit()
            task_id = self._create_export(client, f"p09-d05-{uuid4()}")
            self._run_worker_once()
            before = self._state(task_id)
            self.assertEqual(client.get(f"/academic/reports/exports/{task_id}/download").status_code, 200)
            self._revoke_delegation()
            with psycopg.connect(self.cluster.dsn) as connection:
                delegations = connection.execute(
                    "SELECT course_id, active, valid_to FROM sgi_validator_courses WHERE user_id=%s ORDER BY course_id",
                    (self.validator.user_id,),
                ).fetchall()
            self.assertEqual(delegations[0][0], "curso-ciencia-computacao")
            self.assertEqual(delegations[0][1], False)
            self.assertEqual(delegations[1][0], other_course_id)
            self.assertEqual(delegations[1][1], True)
            blocked = self._assert_blocked_after_change(
                client, task_id, before, cause="VALID_DELEGATION_OUTSIDE_ORIGINAL_EXPORT_SCOPE"
            )
            _write_evidence("P09-D05-insufficient-delegation-scope.json", {"scenario": "D05", "task_id": task_id, "before": before, "delegations": delegations, "blocked": blocked})
        finally:
            client.__exit__(None, None, None)
