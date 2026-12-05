from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
import shutil
import subprocess
from typing import Any, Callable, Iterable, Protocol
from urllib.parse import urlparse
from uuid import uuid4

import psycopg
from psycopg import sql as psycopg_sql
from psycopg.rows import dict_row

from backend.app.infrastructure.artifact_storage import LocalArtifactStorage
from backend.app.infrastructure.evidence_storage import LocalEvidenceStorage
from backend.app.services.artifact_storage import ArtifactStorage
from backend.app.services.evidence_storage import EvidenceIntegrity, EvidenceStorage


class RecoveryError(RuntimeError):
    """Base error for the local recovery capability."""


class RecoveryConfigurationError(RecoveryError):
    pass


class RecoveryConsistencyError(RecoveryError):
    pass


class CommandRunner(Protocol):
    def __call__(self, command: list[str], *, cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]: ...


@dataclass(frozen=True, slots=True)
class RecoveryObject:
    kind: str
    reference: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class RecoverySet:
    set_id: str
    path: Path
    manifest: dict[str, object]


@dataclass(frozen=True, slots=True)
class RecoveryCadenceAssessment:
    reference_at: datetime
    maximum_interval: timedelta
    completed_at: tuple[datetime, ...]
    maximum_observed_interval: timedelta | None
    age_since_last_completion: timedelta | None
    status: str

    def to_sanitized_dict(self) -> dict[str, object]:
        return {
            "reference_at_utc": self.reference_at.astimezone(UTC).isoformat(),
            "configured_maximum_interval_seconds": int(self.maximum_interval.total_seconds()),
            "completed_at_utc": [item.astimezone(UTC).isoformat() for item in self.completed_at],
            "maximum_observed_interval_seconds": (
                None
                if self.maximum_observed_interval is None
                else round(self.maximum_observed_interval.total_seconds(), 3)
            ),
            "age_since_last_completion_seconds": (
                None
                if self.age_since_last_completion is None
                else round(self.age_since_last_completion.total_seconds(), 3)
            ),
            "status": self.status,
        }


def assess_recovery_cadence(
    recovery_sets: Iterable[RecoverySet],
    *,
    reference_at: datetime,
    maximum_interval: timedelta = timedelta(hours=24),
    minimum_completed_sets: int = 3,
) -> RecoveryCadenceAssessment:
    """Assess only the temporal evidence supplied by consistent manifests."""
    if maximum_interval <= timedelta(0):
        raise RecoveryConfigurationError("A janela máxima de recuperação deve ser positiva.")
    completed: list[datetime] = []
    for recovery_set in recovery_sets:
        if recovery_set.manifest.get("result") != "CONSISTENT":
            raise RecoveryConsistencyError("A cadência não aceita conjuntos inconsistentes.")
        value = recovery_set.manifest.get("finished_at")
        if not isinstance(value, str):
            raise RecoveryConsistencyError("Manifesto sem finished_at UTC verificável.")
        timestamp = datetime.fromisoformat(value)
        completed.append(timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=UTC))
    ordered = tuple(sorted(completed))
    reference = reference_at if reference_at.tzinfo else reference_at.replace(tzinfo=UTC)
    intervals = tuple(current - previous for previous, current in zip(ordered, ordered[1:]))
    maximum_observed = max(intervals) if intervals else None
    age = reference - ordered[-1] if ordered else None
    status = (
        "RPO_ATENDIDO_EXPERIMENTALMENTE"
        if len(ordered) >= minimum_completed_sets
        and (maximum_observed is None or maximum_observed <= maximum_interval)
        and age is not None
        and timedelta(0) <= age <= maximum_interval
        else "RPO_NAO_ATENDIDO_EXPERIMENTALMENTE"
    )
    return RecoveryCadenceAssessment(
        reference_at=reference,
        maximum_interval=maximum_interval,
        completed_at=ordered,
        maximum_observed_interval=maximum_observed,
        age_since_last_completion=age,
        status=status,
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _json_dump(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


class LocalRecoveryService:
    """Local, replaceable PostgreSQL + opaque-storage backup/restore capability."""

    _LOCK_KEY = 2_110_008
    _CONSISTENCY_TABLES = (
        "sgi_certificate_metadata_drafts",
        "sgi_certificate_file_references",
        "sgi_certificate_revisions",
        "sgi_certificate_revision_files",
        "sgi_submitted_certificates",
        "sgi_certificate_status_history",
        "sgi_certificate_duplicate_evidence_snapshots",
        "sgi_certificate_duplicate_assessments",
        "sgi_notification_outbox",
        "sgi_task_queue",
        "sgi_report_executions",
        "sgi_report_execution_courses",
        "sgi_report_snapshot_chunks",
        "sgi_report_exports",
        "sgi_report_export_courses",
    )

    def __init__(
        self,
        database_dsn: str,
        *,
        backup_root: Path,
        repository_root: Path,
        evidence_storage: EvidenceStorage,
        artifact_storage: ArtifactStorage,
        pg_dump_command: str | None = None,
        pg_restore_command: str | None = None,
        command_runner: CommandRunner | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._database_dsn = database_dsn
        self._backup_root = backup_root.expanduser().resolve()
        self._repository_root = repository_root.resolve()
        self._evidence_storage = evidence_storage
        self._artifact_storage = artifact_storage
        self._pg_dump_command = pg_dump_command or shutil.which("pg_dump") or "pg_dump"
        self._pg_restore_command = pg_restore_command or shutil.which("pg_restore") or "pg_restore"
        self._run_command = command_runner or self._default_command_runner
        self._clock = clock or _utc_now
        self._validate_backup_root(self._backup_root, self._repository_root)

    def create_backup(self, *, correlation_id: str) -> RecoverySet:
        self._validate_correlation_id(correlation_id)
        self._backup_root.mkdir(parents=True, exist_ok=True)
        set_id = f"ov2_11_{self._clock().strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:12]}"
        set_path = self._backup_root / "sets" / set_id
        set_path.mkdir(parents=True, exist_ok=False)
        started_at = self._clock().astimezone(UTC)
        barrier_id = f"db-advisory-{uuid4().hex}"
        try:
            before, counts, schema_fingerprint, consistency_fingerprint = self._capture_catalog(self._database_dsn)
            dump_path = set_path / "database.dump"
            pg_dump_version = self._run_pg_tool(
                [self._pg_dump_command, "--version"], cwd=set_path, timeout=30
            ).stdout.strip()
            self._require_postgresql_16(pg_dump_version, "pg_dump")
            self._run_pg_tool(
                [
                    self._pg_dump_command,
                    "--format=custom",
                    "--no-owner",
                    "--serializable-deferrable",
                    "--file",
                    str(dump_path),
                    "--dbname",
                    self._database_dsn,
                ],
                cwd=set_path,
                timeout=600,
            )
            pg_restore_version = self._run_pg_tool(
                [self._pg_restore_command, "--version"], cwd=set_path, timeout=30
            ).stdout.strip()
            self._require_postgresql_16(pg_restore_version, "pg_restore")
            self._run_pg_tool(
                [self._pg_restore_command, "--list", str(dump_path)],
                cwd=set_path,
                timeout=120,
            )
            objects = self._copy_objects(set_path, before)
            after, after_counts, after_schema_fingerprint, after_consistency_fingerprint = self._capture_catalog(self._database_dsn)
            if (
                before != after
                or counts != after_counts
                or schema_fingerprint != after_schema_fingerprint
                or consistency_fingerprint != after_consistency_fingerprint
            ):
                raise RecoveryConsistencyError("A barreira de captura detectou alteração concorrente.")
            dump_digest, dump_size = self._file_integrity(dump_path)
            finished_at = self._clock().astimezone(UTC)
            manifest = self._manifest(
                set_id=set_id,
                correlation_id=correlation_id,
                barrier_id=barrier_id,
                started_at=started_at.isoformat(),
                finished_at=finished_at.isoformat(),
                schema_fingerprint=schema_fingerprint,
                postgres_version={"pg_dump": pg_dump_version, "pg_restore": pg_restore_version},
                counts={**counts, "objects": len(objects)},
                dump={"sha256": dump_digest, "size_bytes": dump_size},
                objects=objects,
                capture_strategy="V",
                consistency_fingerprint=consistency_fingerprint,
                result="CONSISTENT",
            )
            _json_dump(set_path / "manifest.json", manifest)
            return RecoverySet(set_id=set_id, path=set_path, manifest=manifest)
        except Exception as exc:
            failure = {
                "set_id": set_id,
                "format_version": "ov2-11-recovery-v1",
                "correlation_id": correlation_id,
                "barrier_id": barrier_id,
                "started_at_utc": started_at.isoformat(),
                "finished_at_utc": self._clock().astimezone(UTC).isoformat(),
                "result": "INCONSISTENT" if isinstance(exc, RecoveryConsistencyError) else "FAILED",
                "failure_class": type(exc).__name__,
            }
            _json_dump(set_path / "manifest.json", failure)
            self._append_alert(
                correlation_id=correlation_id,
                cause=type(exc).__name__,
                target="backup_set",
                terminal_state=str(failure["result"]),
                evidence=set_id,
            )
            raise

    def restore_backup(
        self,
        recovery_set: RecoverySet | Path,
        *,
        target_database_dsn: str,
        target_admin_database_dsn: str,
        target_storage_root: Path,
        correlation_id: str,
    ) -> dict[str, object]:
        self._validate_correlation_id(correlation_id)
        set_path = recovery_set.path if isinstance(recovery_set, RecoverySet) else recovery_set.resolve()
        manifest_path = set_path / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("result") != "CONSISTENT":
            raise RecoveryConsistencyError("Somente um conjunto consistente pode ser restaurado.")
        self._validate_target_database(target_database_dsn)
        target_root = target_storage_root.expanduser().resolve()
        if target_root.exists():
            raise RecoveryConfigurationError("A raiz de restauração deve ser nova e isolada.")
        target_root.mkdir(parents=True, exist_ok=False)
        target_database_created = False
        try:
            self._create_target_database(target_admin_database_dsn, target_database_dsn)
            target_database_created = True
            dump_path = set_path / "database.dump"
            restore_version = self._run_pg_tool(
                [self._pg_restore_command, "--version"], cwd=set_path, timeout=30
            ).stdout.strip()
            self._require_postgresql_16(restore_version, "pg_restore")
            self._run_pg_tool(
                [
                    self._pg_restore_command,
                    "--exit-on-error",
                    "--single-transaction",
                    "--dbname",
                    target_database_dsn,
                    str(dump_path),
                ],
                cwd=set_path,
                timeout=900,
            )
            evidence_root = target_root / "evidence"
            artifact_root = target_root / "artifacts"
            target_evidence = LocalEvidenceStorage(
                evidence_root,
                legacy_path_resolver=lambda file_id: str(evidence_root / "legacy" / file_id),
            )
            target_artifacts = LocalArtifactStorage(artifact_root)
            self._restore_objects(set_path, manifest.get("objects", []), target_evidence, target_artifacts)
            restored_catalog, counts, schema_fingerprint, consistency_fingerprint = self._capture_catalog(
                target_database_dsn,
                evidence_storage=target_evidence,
                artifact_storage=target_artifacts,
            )
            expected_catalog = {
                (str(item["kind"]), str(item["reference"])): str(item["sha256"])
                for item in manifest.get("objects", [])
            }
            if restored_catalog != expected_catalog:
                raise RecoveryConsistencyError("A reconciliação banco-storage divergiu do manifesto.")
            if schema_fingerprint != manifest.get("schema_fingerprint"):
                raise RecoveryConsistencyError("O fingerprint do schema restaurado divergiu do manifesto.")
            if consistency_fingerprint != manifest.get("consistency_fingerprint"):
                raise RecoveryConsistencyError("O marcador de consistência restaurado divergiu do manifesto.")
            expected_counts = manifest.get("counts", {})
            for name in (
                "outbox",
                "tasks",
                "orphan_notification_tasks",
                "orphan_report_result_tasks",
            ):
                if counts.get(name) != expected_counts.get(name):
                    raise RecoveryConsistencyError(f"A contagem restaurada de {name} divergiu do manifesto.")
            result = {
                "set_id": manifest["set_id"],
                "correlation_id": correlation_id,
                "result": "RESTORED_AND_RECONCILED",
                "reconciliation": {
                    "objects": len(restored_catalog),
                    "outbox": counts.get("outbox", 0),
                    "tasks": counts.get("tasks", 0),
                },
            }
            _json_dump(set_path / "restore-result.json", result)
            return result
        except Exception as exc:
            shutil.rmtree(target_root, ignore_errors=True)
            if target_database_created:
                self._drop_target_database(target_admin_database_dsn, target_database_dsn)
            self._append_alert(
                correlation_id=correlation_id,
                cause=type(exc).__name__,
                target="restore_target",
                terminal_state="RECONCILIATION_REQUIRED" if isinstance(exc, RecoveryConsistencyError) else "FAILED",
                evidence=str(manifest.get("set_id", "unknown")),
            )
            raise

    def _capture_catalog(
        self,
        dsn: str,
        *,
        evidence_storage: EvidenceStorage | None = None,
        artifact_storage: ArtifactStorage | None = None,
    ) -> tuple[dict[tuple[str, str], str], dict[str, int], str, str]:
        evidence = evidence_storage or self._evidence_storage
        artifacts = artifact_storage or self._artifact_storage
        with psycopg.connect(dsn, row_factory=dict_row) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (self._LOCK_KEY,))
            rows = connection.execute(
                """
                SELECT 'evidence' AS kind, storage_reference AS reference,
                       content_hash_algorithm AS algorithm, content_hash AS digest,
                       size_bytes AS size_bytes
                FROM sgi_certificate_file_references
                UNION
                SELECT 'evidence', storage_reference, content_hash_algorithm,
                       content_hash, file_size_bytes
                FROM sgi_certificate_revision_files
                UNION
                SELECT 'artifact', object_reference, 'sha256-v1', sha256, size_bytes
                FROM sgi_report_snapshot_chunks
                UNION
                SELECT 'artifact', object_reference, 'sha256-v1', sha256, size_bytes
                FROM sgi_report_exports
                WHERE object_reference IS NOT NULL
                """
            ).fetchall()
            catalog: dict[tuple[str, str], str] = {}
            for row in rows:
                kind = str(row["kind"])
                reference = str(row["reference"])
                content = self._read_object(evidence, artifacts, kind, reference, row.get("algorithm"), row.get("digest"), row.get("size_bytes"))
                digest = hashlib.sha256(content).hexdigest()
                key = (kind, reference)
                previous = catalog.get(key)
                if previous is not None and previous != digest:
                    raise RecoveryConsistencyError("A mesma referência foi encontrada com hashes divergentes.")
                catalog[key] = digest
            counts = {
                "outbox": int(connection.execute("SELECT COUNT(*) AS total FROM sgi_notification_outbox").fetchone()["total"]),
                "tasks": int(connection.execute("SELECT COUNT(*) AS total FROM sgi_task_queue").fetchone()["total"]),
                "orphan_notification_tasks": int(
                    connection.execute(
                        """
                        SELECT COUNT(*) AS total
                        FROM sgi_task_queue AS task
                        WHERE task.task_type = 'DELIVER_INTERNAL_NOTIFICATION'
                          AND (
                              task.metadata->>'outbox_id' IS NULL
                              OR NOT EXISTS (
                                  SELECT 1
                                  FROM sgi_notification_outbox AS outbox
                                  WHERE outbox.outbox_id = task.metadata->>'outbox_id'
                              )
                          )
                        """
                    ).fetchone()["total"]
                ),
                "orphan_report_result_tasks": int(
                    connection.execute(
                        """
                        SELECT COUNT(*) AS total
                        FROM sgi_task_queue AS task
                        WHERE (
                              task.result_kind = 'REPORT_SNAPSHOT'
                              AND NOT EXISTS (
                                  SELECT 1
                                  FROM sgi_report_snapshot_chunks AS chunk
                                  WHERE chunk.object_reference = task.result_reference
                              )
                          )
                          OR (
                              task.result_kind = 'CSV_EXPORT'
                              AND NOT EXISTS (
                                  SELECT 1
                                  FROM sgi_report_exports AS export
                                  WHERE export.object_reference = task.result_reference
                              )
                          )
                        """
                    ).fetchone()["total"]
                ),
            }
            schema_fingerprint = self._schema_fingerprint(connection)
            consistency_fingerprint = self._consistency_fingerprint(
                connection,
                catalog,
                evidence,
                artifacts,
            )
        return catalog, counts, schema_fingerprint, consistency_fingerprint

    def _consistency_fingerprint(
        self,
        connection: Any,
        catalog: dict[tuple[str, str], str],
        evidence: EvidenceStorage,
        artifacts: ArtifactStorage,
    ) -> str:
        """Fingerprint mutable rows and opaque-object inventory without persisting content."""
        table_fingerprints: list[str] = []
        for table in self._CONSISTENCY_TABLES:
            rows = connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            encoded = json.dumps(
                [dict(row) for row in rows],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
            table_fingerprints.append(f"db:{table}:{hashlib.sha256(encoded).hexdigest()}")

        expected_evidence = {reference for kind, reference in catalog if kind == "evidence"}
        expected_artifacts = {reference for kind, reference in catalog if kind == "artifact"}
        evidence_references = set(getattr(evidence, "list_references", lambda: ())())
        artifact_references = set(getattr(artifacts, "list_references", lambda: ())())
        if evidence_references - expected_evidence or artifact_references - expected_artifacts:
            raise RecoveryConsistencyError("O storage contém objeto sem referência no catálogo.")

        object_fingerprints = [
            f"catalog:{kind}:{reference}:{digest}"
            for (kind, reference), digest in sorted(catalog.items())
        ]
        object_fingerprints.extend(f"storage:evidence:{reference}" for reference in sorted(evidence_references))
        object_fingerprints.extend(f"storage:artifact:{reference}" for reference in sorted(artifact_references))
        payload = "\n".join(table_fingerprints + object_fingerprints).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def _copy_objects(self, set_path: Path, catalog: dict[tuple[str, str], str]) -> list[dict[str, object]]:
        objects: list[dict[str, object]] = []
        for (kind, reference), digest in sorted(catalog.items()):
            if kind == "evidence":
                content = self._evidence_storage.read(reference, expected_integrity=None).content
            else:
                content = b"".join(self._artifact_storage.iter_bytes(reference))
            actual_digest = hashlib.sha256(content).hexdigest()
            if actual_digest != digest:
                raise RecoveryConsistencyError("A integridade do objeto mudou durante a captura.")
            target = set_path / "objects" / kind / digest[:2] / f"{digest}.bin"
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if target.read_bytes() != content:
                    raise RecoveryConsistencyError("Colisão de objeto no conjunto de recuperação.")
            else:
                target.write_bytes(content)
            objects.append(
                {
                    "kind": kind,
                    "reference": reference,
                    "sha256": digest,
                    "size_bytes": len(content),
                }
            )
        return objects

    def _restore_objects(
        self,
        set_path: Path,
        objects: object,
        evidence_storage: LocalEvidenceStorage,
        artifact_storage: LocalArtifactStorage,
    ) -> None:
        if not isinstance(objects, list):
            raise RecoveryConsistencyError("Manifesto sem lista de objetos.")
        for item in objects:
            if not isinstance(item, dict):
                raise RecoveryConsistencyError("Manifesto de objeto inválido.")
            kind = str(item["kind"])
            reference = str(item["reference"])
            digest = str(item["sha256"])
            size_bytes = int(item["size_bytes"])
            source = set_path / "objects" / kind / digest[:2] / f"{digest}.bin"
            content = source.read_bytes()
            if kind == "evidence":
                evidence_storage.restore(
                    reference,
                    content,
                    expected_integrity=EvidenceIntegrity(algorithm="sha256-v1", digest=digest),
                )
            elif kind == "artifact":
                artifact_storage.restore(reference, content, sha256=digest, size_bytes=size_bytes)
            else:
                raise RecoveryConsistencyError("Tipo de objeto não suportado no manifesto.")

    def _read_object(self, evidence, artifacts, kind, reference, algorithm, digest, size_bytes) -> bytes:
        if kind == "evidence":
            expected = None
            if algorithm and digest:
                expected = EvidenceIntegrity(algorithm=str(algorithm), digest=str(digest))
            content = evidence.read(reference, expected_integrity=expected).content
        elif kind == "artifact":
            content = b"".join(artifacts.iter_bytes(reference))
        else:
            raise RecoveryConsistencyError("Tipo de objeto desconhecido.")
        if size_bytes is not None and len(content) != int(size_bytes):
            raise RecoveryConsistencyError("O tamanho do objeto divergiu do catálogo.")
        return content

    def _schema_fingerprint(self, connection) -> str:
        history = connection.execute("SELECT to_regclass('public.flyway_schema_history') AS history").fetchone()
        if not history or history["history"] is None:
            value = "schema-history-unavailable"
            return hashlib.sha256(value.encode("utf-8")).hexdigest()
        row = connection.execute(
            """
            SELECT COALESCE(
                string_agg(version || ':' || COALESCE(checksum::text, ''), ',' ORDER BY installed_rank),
                'schema-history-unavailable'
            ) AS fingerprint
            FROM flyway_schema_history
            """
        ).fetchone()
        return hashlib.sha256(str(row["fingerprint"]).encode("utf-8")).hexdigest()

    def _manifest(self, **values: object) -> dict[str, object]:
        return {
            "format_version": "ov2-11-recovery-v1",
            **values,
        }

    def _append_alert(self, *, correlation_id: str, cause: str, target: str, terminal_state: str, evidence: str) -> None:
        self._backup_root.mkdir(parents=True, exist_ok=True)
        alert = {
            "correlation_id": correlation_id,
            "cause_class": cause,
            "target": target,
            "occurred_at_utc": self._clock().astimezone(UTC).isoformat(),
            "terminal_state": terminal_state,
            "evidence": evidence,
        }
        with (self._backup_root / "alerts.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(alert, ensure_ascii=False, sort_keys=True) + "\n")

    def _create_target_database(self, admin_dsn: str, target_dsn: str) -> None:
        target_name = self._database_name(target_dsn)
        if not admin_dsn or admin_dsn == target_dsn:
            raise RecoveryConfigurationError("Restore exige uma conexão administrativa separada para criar o alvo novo.")
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            exists = connection.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                (target_name,),
            ).fetchone()
            if exists:
                raise RecoveryConfigurationError("O banco alvo já existe e não pode ser sobrescrito.")
            connection.execute(
                psycopg_sql.SQL("CREATE DATABASE {} ").format(psycopg_sql.Identifier(target_name))
            )

    def _drop_target_database(self, admin_dsn: str, target_dsn: str) -> None:
        target_name = self._database_name(target_dsn)
        try:
            with psycopg.connect(admin_dsn, autocommit=True) as connection:
                connection.execute(
                    psycopg_sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        psycopg_sql.Identifier(target_name)
                    )
                )
        except Exception as exc:
            self._append_alert(
                correlation_id="recovery-cleanup",
                cause=type(exc).__name__,
                target="restore_target_database_cleanup",
                terminal_state="RECONCILIATION_REQUIRED",
                evidence=target_name,
            )

    @staticmethod
    def _database_name(dsn: str) -> str:
        parsed = urlparse(dsn)
        name = parsed.path.lstrip("/")
        if not name or "/" in name or "\\" in name:
            raise RecoveryConfigurationError("DSN de banco alvo inválida.")
        return name

    def _validate_target_database(self, dsn: str) -> None:
        parsed = urlparse(dsn)
        database_name = parsed.path.lstrip("/")
        if (
            parsed.scheme not in {"postgres", "postgresql"}
            or not database_name.startswith(("sgi_e2e_", "sgi_test_"))
            or not database_name.replace("_", "").isalnum()
        ):
            raise RecoveryConfigurationError("O banco alvo deve ser PostgreSQL isolado sgi_e2e_* ou sgi_test_*.")

    def _run_pg_tool(self, command: list[str], *, cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
        result = self._run_command(command, cwd=cwd, timeout=timeout)
        if result.returncode != 0:
            raise RecoveryError("A ferramenta PostgreSQL falhou; consulte o diagnóstico sanitizado local.")
        return result

    @staticmethod
    def _default_command_runner(command: list[str], *, cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command,
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=os.environ.copy(),
        )

    @staticmethod
    def _require_postgresql_16(version: str, tool: str) -> None:
        if "16." not in version and not version.endswith(" 16"):
            raise RecoveryConfigurationError(f"{tool} precisa ser PostgreSQL 16.")

    @staticmethod
    def _file_integrity(path: Path) -> tuple[str, int]:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        return digest.hexdigest(), size

    @staticmethod
    def _validate_backup_root(root: Path, repository_root: Path) -> None:
        if root == repository_root or root == Path.cwd().resolve() or root == Path(root.anchor):
            raise RecoveryConfigurationError("A raiz de recuperação não pode ser uma raiz operacional ampla.")

    @staticmethod
    def _validate_correlation_id(value: str) -> None:
        if not isinstance(value, str) or not value.strip() or len(value) > 120:
            raise RecoveryConfigurationError("Correlação de recuperação inválida.")
