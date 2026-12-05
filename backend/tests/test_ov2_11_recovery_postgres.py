from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from urllib.parse import urlparse

import psycopg
from psycopg.types.json import Jsonb

from backend.app.infrastructure.artifact_storage import LocalArtifactStorage
from backend.app.infrastructure.evidence_storage import LocalEvidenceStorage
from backend.app.services.acex_inventory import AcExInventoryService
from backend.app.services.recovery import (
    RecoveryConsistencyError,
    RecoveryError,
    LocalRecoveryService,
    assess_recovery_cadence,
)
from backend.app.services.retention import (
    RetentionArtifactClass,
    RetentionCandidate,
    RetentionService,
    default_retention_policy,
)
from backend.tests.migration_support import apply_migrations
from backend.tests.postgres_support import PostgresTestCluster


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUN_POSTGRES = os.getenv("SGI_OV2_11_RUN_POSTGRES") == "1"


@unittest.skipUnless(RUN_POSTGRES, "ensaio local autorizado somente com SGI_OV2_11_RUN_POSTGRES=1")
class OV211PostgresRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        configured_url = os.getenv("SGI_TEST_DATABASE_URL")
        if configured_url and urlparse(configured_url).hostname not in {"127.0.0.1", "localhost"}:
            raise unittest.SkipTest("ensaio exige PostgreSQL local isolado, não alvo remoto")
        cls.cluster = PostgresTestCluster.start()
        apply_migrations(cls.cluster.dsn)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def test_three_nominal_restores_and_controlled_manifest_divergence(self) -> None:
        with tempfile.TemporaryDirectory(dir=PROJECT_ROOT / "var") as temp:
            root = Path(temp)
            source_evidence = LocalEvidenceStorage(root / "source-evidence")
            source_artifacts = LocalArtifactStorage(root / "source-artifacts")
            content = b"OV2-11 synthetic evidence; no academic document."
            stored = source_evidence.store(content)
            self._seed_database(stored.reference, stored.integrity.digest, len(content))
            service = LocalRecoveryService(
                self.cluster.dsn,
                backup_root=root / "recovery",
                repository_root=PROJECT_ROOT,
                evidence_storage=source_evidence,
                artifact_storage=source_artifacts,
            )

            nominal: list[dict[str, object]] = []
            recovery_sets = []
            acex_evidence: dict[str, object] | None = None
            for index in range(1, 4):
                started = time.monotonic()
                recovery_set = service.create_backup(correlation_id=f"ov2-11-nominal-{index}")
                recovery_sets.append(recovery_set)
                target_name = f"sgi_e2e_ov2_11_{index}_{recovery_set.set_id[-8:]}"
                target_dsn = self._replace_database(self.cluster.dsn, target_name)
                result = service.restore_backup(
                    recovery_set.path,
                    target_database_dsn=target_dsn,
                    target_admin_database_dsn=self._replace_database(self.cluster.dsn, "postgres"),
                    target_storage_root=root / f"target-{index}",
                    correlation_id=f"ov2-11-restore-{index}",
                )
                elapsed = time.monotonic() - started
                self.assertEqual(result["result"], "RESTORED_AND_RECONCILED")
                with psycopg.connect(target_dsn) as connection:
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM sgi_task_queue").fetchone()[0], 1)
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM sgi_notification_outbox").fetchone()[0], 1)
                    if index == 1:
                        self._verify_retention_after_restore(
                            connection,
                            target_evidence_root=root / "target-1" / "evidence",
                            storage_reference=stored.reference,
                        )
                        acex_evidence = self._verify_acex_inventory(connection)
                nominal.append({"index": index, "rto_seconds": round(elapsed, 3)})

            cadence = assess_recovery_cadence(
                recovery_sets,
                reference_at=datetime.now(UTC),
            )
            self.assertEqual(cadence.status, "RPO_ATENDIDO_EXPERIMENTALMENTE")

            class NonCooperativeWriterRecovery(LocalRecoveryService):
                def _copy_objects(self, set_path, catalog):
                    objects = super()._copy_objects(set_path, catalog)
                    with psycopg.connect(self._database_dsn) as connection:
                        connection.execute(
                            """
                            UPDATE sgi_task_queue
                            SET metadata = metadata || '{"non_cooperative_writer": true}'::jsonb
                            WHERE task_id = 'ov2-11-synthetic-task'
                            """
                        )
                        connection.commit()
                    return objects

            noncooperative_service = NonCooperativeWriterRecovery(
                self.cluster.dsn,
                backup_root=root / "recovery",
                repository_root=PROJECT_ROOT,
                evidence_storage=source_evidence,
                artifact_storage=source_artifacts,
            )
            with self.assertRaises(RecoveryConsistencyError):
                noncooperative_service.create_backup(correlation_id="ov2-11-noncooperative")
            alerts = (root / "recovery" / "alerts.jsonl").read_text(encoding="utf-8")
            self.assertIn('"correlation_id": "ov2-11-noncooperative"', alerts)

            interrupted_name = "sgi_e2e_ov2_11_interrupted"
            interrupted_dsn = self._replace_database(self.cluster.dsn, interrupted_name)

            def interrupting_runner(command, *, cwd, timeout):
                if "--exit-on-error" in command:
                    process = subprocess.Popen(
                        command,
                        cwd=cwd,
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                    process.kill()
                    stdout, stderr = process.communicate(timeout=30)
                    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
                return LocalRecoveryService._default_command_runner(command, cwd=cwd, timeout=timeout)

            interrupted_service = LocalRecoveryService(
                self.cluster.dsn,
                backup_root=root / "recovery",
                repository_root=PROJECT_ROOT,
                evidence_storage=source_evidence,
                artifact_storage=source_artifacts,
                command_runner=interrupting_runner,
            )
            with self.assertRaises(RecoveryError):
                interrupted_service.restore_backup(
                    recovery_sets[0].path,
                    target_database_dsn=interrupted_dsn,
                    target_admin_database_dsn=self._replace_database(self.cluster.dsn, "postgres"),
                    target_storage_root=root / "interrupted-target",
                    correlation_id="ov2-11-interrupted",
                )
            with psycopg.connect(self._replace_database(self.cluster.dsn, "postgres")) as connection:
                self.assertIsNone(connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (interrupted_name,)).fetchone())
            self.assertFalse((root / "interrupted-target").exists())
            alerts = (root / "recovery" / "alerts.jsonl").read_text(encoding="utf-8")
            self.assertIn('"correlation_id": "ov2-11-interrupted"', alerts)
            self.assertIn('"terminal_state": "FAILED"', alerts)

            tampered_root = root / "tampered-set"
            shutil.copytree(root / "recovery" / "sets" / next(iter(sorted(p.name for p in (root / "recovery" / "sets").iterdir()))), tampered_root)
            manifest_path = tampered_root / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["objects"][0]["sha256"] = "0" * 64
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            divergent_name = "sgi_e2e_ov2_11_divergent"
            divergent_dsn = self._replace_database(self.cluster.dsn, divergent_name)
            with self.assertRaises((RecoveryConsistencyError, FileNotFoundError)):
                service.restore_backup(
                    tampered_root,
                    target_database_dsn=divergent_dsn,
                    target_admin_database_dsn=self._replace_database(self.cluster.dsn, "postgres"),
                    target_storage_root=root / "divergent-target",
                    correlation_id="ov2-11-divergent",
                )
            with psycopg.connect(self._replace_database(self.cluster.dsn, "postgres")) as connection:
                self.assertIsNone(connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (divergent_name,)).fetchone())
            self.assertFalse((root / "divergent-target").exists())
            print(
                "OV2-11_RECOVERY_EVIDENCE "
                + json.dumps(
                    {
                        "nominal": nominal,
                        "cadence": cadence.to_sanitized_dict(),
                        "interruption": "FAILED_SAFE_NO_RESIDUES",
                        "divergence": "RECONCILIATION_REQUIRED_OR_FAILED",
                        "retention_after_restore": "DRY_RUN_RECONCILED_NO_DISCARD",
                        "acex_database": acex_evidence,
                    },
                    sort_keys=True,
                )
            )

    def _verify_retention_after_restore(self, connection, *, target_evidence_root: Path, storage_reference: str) -> None:
        row = connection.execute(
            """
            SELECT file_reference.storage_reference, metadata.status, metadata.updated_at
            FROM sgi_certificate_file_references AS file_reference
            JOIN sgi_certificate_metadata_drafts AS metadata
              ON metadata.metadata_id = file_reference.metadata_id
            WHERE file_reference.storage_reference = %s
            """,
            (storage_reference,),
        ).fetchone()
        self.assertIsNotNone(row)
        target_evidence = LocalEvidenceStorage(target_evidence_root)
        self.assertTrue(target_evidence.verify(storage_reference, expected_integrity=None).exists)
        candidate = RetentionCandidate(
            reference=str(row[0]),
            artifact_class=RetentionArtifactClass.ORIGINAL,
            state=str(row[1]),
            occurred_at=row[2],
            synthetic=True,
        )
        retention = RetentionService(default_retention_policy())
        first = retention.dry_run([candidate], reference_at=datetime.now(UTC))
        second = retention.dry_run([candidate], reference_at=datetime.now(UTC))
        self.assertEqual(first.decisions[0].action, "PRESERVE")
        self.assertEqual(first.decisions[0].reason, "ORIGINAL_AFTER_SIX_MONTHS_NOT_DUE")
        self.assertEqual(first.policy_fingerprint, second.policy_fingerprint)

    def _verify_acex_inventory(self, connection) -> dict[str, object]:
        service = AcExInventoryService()
        repository_inventory = service.inventory_repository(PROJECT_ROOT, head="synthetic-head", dirty=False)
        database_inventory = service.inventory_database(connection, repository_inventory)
        self.assertTrue(service.verify_database_inventory(connection, database_inventory))
        self.assertEqual(database_inventory.real_data_count, 0)
        self.assertTrue(
            any(
                item.classification == "SCHEMA_OR_REFERENCE_CANDIDATE"
                for item in database_inventory.database_occurrences
            )
        )
        return {
            "status": database_inventory.status,
            "real_data_count": database_inventory.real_data_count,
            "occurrences": [
                {
                    "table_name": item.table_name,
                    "column_name": item.column_name,
                    "match_count": item.match_count,
                    "classification": item.classification,
                }
                for item in database_inventory.database_occurrences
                if item.match_count > 0
            ],
            "independent_verification": True,
        }

    def _seed_database(self, storage_reference: str, digest: str, size_bytes: int) -> None:
        now = datetime.now(UTC)
        user_id = "ov2-11-synthetic-user"
        profile_id = "ov2-11-synthetic-profile"
        metadata_id = "ov2-11-synthetic-metadata"
        file_id = "ov2-11-synthetic-file"
        outbox_id = "ov2-11-synthetic-outbox"
        task_id = "ov2-11-synthetic-task"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_user_accounts (user_id, name, email, profile, password_hash, status, active, created_at, updated_at)
                VALUES (%s, %s, %s, 'ALUNO', 'synthetic', 'ATIVA', TRUE, %s, %s)
                """,
                (user_id, "Synthetic OV2-11", "ov2-11-synthetic@example.invalid", now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_academic_profiles
                    (profile_id, user_id, course_id, grade_id, enrollment, current_period, academic_status, admission_year, created_at, updated_at)
                VALUES (%s, %s, 'curso-ciencia-computacao', 'grade-ciencia-computacao-2023', %s, 1, 'ATIVO', 2026, %s, %s)
                """,
                (profile_id, user_id, "ov2-11-synthetic-enrollment", now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_certificate_metadata_drafts
                    (metadata_id, user_id, profile_id, course_id, grade_id, category_id, category_nature, subtype,
                     activity_title, declared_hours, realization_month, realization_year, reference_semester,
                     responsible_institution, proof_type, status, created_at, updated_at)
                VALUES (%s, %s, %s, 'curso-ciencia-computacao', 'grade-ciencia-computacao-2023',
                        'AC_ANTIGA_01', 'AC', 'PALESTRANTE_APRESENTADOR', 'Synthetic OV2-11', 1, 1, 2026,
                        '2026.1', 'Synthetic institution', 'DOCUMENTO', 'METADADOS_PREENCHIDOS', %s, %s)
                """,
                (metadata_id, user_id, profile_id, now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_certificate_file_references
                    (file_id, metadata_id, user_id, original_filename, stored_filename, storage_path,
                     extension, size_bytes, mime_type, uploaded_at, storage_reference,
                     content_hash_algorithm, content_hash, draft_position, detached_at)
                VALUES (%s, %s, %s, 'synthetic.pdf', 'synthetic.pdf', NULL, 'pdf', %s,
                        'application/pdf', %s, %s, 'sha256-v1', %s, 1, NULL)
                """,
                (file_id, metadata_id, user_id, size_bytes, now, storage_reference, digest),
            )
            connection.execute(
                """
                INSERT INTO sgi_notification_outbox
                    (outbox_id, event_type, related_entity_type, related_entity_id, course_id, recipient_user_id,
                     channel, status, idempotency_key, correlation_id, title, message, attempt_count,
                     next_attempt_at, created_at, updated_at)
                VALUES (%s, 'CERTIFICATE_SUBMITTED', 'certificate', %s, 'curso-ciencia-computacao', %s,
                        'INTERNAL', 'PENDING', %s, 'ov2-11-seed', 'Synthetic notification', 'Synthetic notification body',
                        0, %s, %s, %s)
                """,
                (outbox_id, file_id, user_id, "ov2-11-idempotency", now, now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_task_queue
                    (task_id, task_type, idempotency_key, status, priority, attempt_count, max_attempts,
                     next_attempt_at, timeout_seconds, correlation_id, related_entity_type, related_entity_id,
                     course_id, metadata, created_at, updated_at)
                VALUES (%s, 'DELIVER_INTERNAL_NOTIFICATION', %s, 'PENDING', 100, 0, 3, %s, 60, 'ov2-11-seed',
                        'certificate', %s, 'curso-ciencia-computacao', %s, %s, %s)
                """,
                (task_id, "ov2-11-task-idempotency", now, file_id, Jsonb({"outbox_id": outbox_id}), now, now),
            )
            connection.commit()

    @staticmethod
    def _replace_database(dsn: str, database: str) -> str:
        parsed = urlparse(dsn)
        return parsed._replace(path=f"/{database}").geturl()


if __name__ == "__main__":
    unittest.main()
