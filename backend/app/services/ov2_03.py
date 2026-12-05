from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
from typing import Protocol
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from backend.app.domain.accounts import UserAccount
from backend.app.domain.audit import AuditActor, AuditEvent
from backend.app.domain.certificates import CertificateRevision
from backend.app.domain.ov2_03 import (
    ComparisonFile,
    ComparisonStatus,
    CurricularEvaluationInput,
    HistoryItem,
    compare_file_collections,
    evaluate_curricular_recommendation,
)
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.evidence_storage import (
    EvidenceIntegrity,
    EvidenceStorage,
    EvidenceStorageError,
)


CALCULATION_EVENT = "REDUNDANCY_CALCULATION_PREPARED"
RECOMMENDATION_EVENT = "REDUNDANCY_RECOMMENDATION_PREPARED"
AUDIT_EVENT_TYPES = [CALCULATION_EVENT, RECOMMENDATION_EVENT]


class ComparisonRepository(Protocol):
    def get_validator_certificate_detail_by_course_ids(
        self, certificate_id: str, course_ids: tuple[str, ...]
    ): ...

    def list_certificate_revisions_by_course_ids(
        self, certificate_id: str, course_ids: tuple[str, ...]
    ) -> list[CertificateRevision]: ...

    def get_certificate_revision_file_by_course_ids(
        self,
        certificate_id: str,
        revision_id: str,
        course_ids: tuple[str, ...],
        file_id: str | None = None,
    ): ...


class TransactionalAuditWriter(Protocol):
    def append_event_in_transaction(self, event: AuditEvent, connection) -> AuditEvent: ...


class ComparisonAuditPersistenceError(RuntimeError):
    pass


class ComparisonResourceNotFoundError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ComparisonReadResult:
    correlation_id: str
    base: dict[str, str]
    target: dict[str, str]
    comparison_evidence: dict[str, object]
    redundancy_recommendation: dict[str, object]
    limitations: list[dict[str, str]]
    technical_audit: dict[str, object]
    evidence_snapshot_id: str | None = None
    evidence_snapshot_digest_sha256: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "correlation_id": self.correlation_id,
            "base": self.base,
            "target": self.target,
            "comparison_evidence": self.comparison_evidence,
            "redundancy_recommendation": self.redundancy_recommendation,
            "limitations": self.limitations,
            "technical_audit": self.technical_audit,
            "evidence_snapshot_id": self.evidence_snapshot_id,
            "evidence_snapshot_digest_sha256": self.evidence_snapshot_digest_sha256,
        }


class OV203ComparisonService:
    def __init__(
        self,
        *,
        repository: ComparisonRepository,
        evidence_storage: EvidenceStorage,
        audit_service: AuditService,
        audit_writer: TransactionalAuditWriter,
        database_dsn: str,
    ) -> None:
        self._repository = repository
        self._evidence_storage = evidence_storage
        self._audit_service = audit_service
        self._audit_writer = audit_writer
        self._database_dsn = database_dsn

    def compare(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        target_certificate_id: str,
        base_revision_id: str,
        target_revision_id: str,
        course_ids: tuple[str, ...],
        correlation_id: str,
    ) -> ComparisonReadResult | None:
        base_detail = self._repository.get_validator_certificate_detail_by_course_ids(
            certificate_id, course_ids
        )
        target_detail = self._repository.get_validator_certificate_detail_by_course_ids(
            target_certificate_id, course_ids
        )
        if base_detail is None or target_detail is None:
            return None
        if not self._same_context(base_detail, target_detail):
            return None
        if certificate_id == target_certificate_id and base_revision_id == target_revision_id:
            return None

        base_revision = self._find_revision(certificate_id, base_revision_id, course_ids)
        target_revision = self._find_revision(target_certificate_id, target_revision_id, course_ids)
        if base_revision is None or target_revision is None:
            return None
        if base_revision.revision_id == target_revision.revision_id:
            return None

        base_files = self._comparison_files(
            certificate_id=certificate_id,
            revision=base_revision,
            course_ids=course_ids,
        )
        target_files = self._comparison_files(
            certificate_id=target_certificate_id,
            revision=target_revision,
            course_ids=course_ids,
        )
        comparison = compare_file_collections(base_files, target_files)
        recommendation = self._recommendation(base_detail, base_revision)
        limitation_items = list(comparison.limitations)
        if recommendation["status"] == "INCONCLUSIVO":
            limitation_items.append(
                {
                    "code": str(recommendation["reason_code"]),
                    "message": "Recomendacao curricular inconclusiva no snapshot disponivel.",
                }
            )
        limitation_items = _unique_limitations(limitation_items)
        events, snapshot_id, snapshot_digest = self._append_audit_events(
            account=account,
            certificate_id=certificate_id,
            course_id=base_detail.course_id,
            base_revision_id=base_revision_id,
            target_certificate_id=target_certificate_id,
            target_revision_id=target_revision_id,
            comparison_status=comparison.status.value,
            comparison_reason_code=comparison.reason_code,
            recommendation_status=str(recommendation["status"]),
            recommendation_reason_code=(
                str(recommendation["reason_code"])
                if recommendation["reason_code"] is not None
                else None
            ),
            correlation_id=correlation_id,
        )
        technical_audit = {
            "event_types": AUDIT_EVENT_TYPES,
            "events": [
                {
                    "event_type": event.action_type,
                    "event_id": event.event_id,
                    "occurred_at": event.occurred_at.isoformat().replace("+00:00", "Z"),
                }
                for event in events
            ],
        }
        return ComparisonReadResult(
            correlation_id=correlation_id,
            base={"certificate_id": certificate_id, "revision_id": base_revision_id},
            target={"certificate_id": target_certificate_id, "revision_id": target_revision_id},
            comparison_evidence={
                **comparison.as_dict(),
            },
            redundancy_recommendation=recommendation,
            limitations=limitation_items,
            technical_audit=technical_audit,
            evidence_snapshot_id=snapshot_id,
            evidence_snapshot_digest_sha256=snapshot_digest,
        )

    def _same_context(self, base_detail, target_detail) -> bool:
        return (
            base_detail.user_id == target_detail.user_id
            and base_detail.course_id == target_detail.course_id
            and base_detail.grade_id == target_detail.grade_id
        )

    def _find_revision(
        self,
        certificate_id: str,
        revision_id: str,
        course_ids: tuple[str, ...],
    ) -> CertificateRevision | None:
        revisions = self._repository.list_certificate_revisions_by_course_ids(
            certificate_id, course_ids
        )
        return next((item for item in revisions if item.revision_id == revision_id), None)

    def _comparison_files(
        self,
        *,
        certificate_id: str,
        revision: CertificateRevision,
        course_ids: tuple[str, ...],
    ) -> list[ComparisonFile]:
        files: list[ComparisonFile] = []
        for item in revision.files:
            reference = self._repository.get_certificate_revision_file_by_course_ids(
                certificate_id,
                revision.revision_id,
                course_ids,
                item.file_id,
            )
            content: bytes | None = None
            algorithm: str | None = None
            digest: str | None = None
            hash_size: int | None = None
            name = item.original_filename
            mime_type = item.mime_type
            extension = item.extension
            size_bytes = item.size_bytes
            if reference is not None:
                name = reference.original_filename
                mime_type = reference.mime_type
                extension = reference.extension
                size_bytes = reference.size_bytes
                algorithm = reference.content_hash_algorithm
                digest = reference.content_hash
                hash_size = reference.size_bytes
                try:
                    expected = (
                        EvidenceIntegrity(algorithm=algorithm, digest=digest)
                        if algorithm is not None and digest is not None
                        else None
                    )
                    evidence = self._evidence_storage.read(
                        reference.storage_reference,
                        expected_integrity=expected,
                    )
                    if evidence.size_bytes == reference.size_bytes:
                        content = evidence.content
                except EvidenceStorageError:
                    content = None
            else:
                raise ComparisonResourceNotFoundError(
                    "Arquivo da revisao nao pertence ao recurso solicitado."
                )
            files.append(
                ComparisonFile(
                    file_id=item.file_id,
                    position=item.position,
                    name=name,
                    mime_type=mime_type,
                    extension=extension,
                    size_bytes=size_bytes,
                    content=content,
                    metadata={
                        "title": revision.activity_title,
                        "responsible_institution": revision.responsible_institution,
                        "realization_month_year": f"{revision.realization_year:04d}-{revision.realization_month:02d}",
                        "declared_hours": revision.declared_hours,
                        "reference_semester": revision.reference_semester,
                        "category": revision.category_id,
                        "subtype": revision.subtype,
                        "proof_type": revision.proof_type,
                        "project_name": revision.project_name,
                        "project_condition": revision.project_condition.value,
                        "scholarship_condition": revision.scholarship_condition.value,
                    },
                    persisted_hash_algorithm=algorithm,
                    persisted_hash_value=digest,
                    persisted_hash_size_bytes=hash_size,
                )
            )
        return files

    def _recommendation(self, detail, revision: CertificateRevision) -> dict[str, object]:
        snapshot = revision.academic_calculation_snapshot
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("ov2_03"), dict):
            return _inconclusive_recommendation("HISTORICO_INCOMPLETO")
        context = snapshot["ov2_03"]
        try:
            history_items = tuple(
                HistoryItem(**item)
                for item in context.get("history_items", [])
                if isinstance(item, dict)
            )
            evaluation_input = CurricularEvaluationInput(
                student_id=detail.user_id,
                course_id=detail.course_id,
                curriculum_id=detail.grade_id,
                curricular_entity_id=str(context["curricular_entity_id"]),
                category=str(context["category"]),
                subtype=context.get("subtype"),
                semester_or_period=str(context["semester_or_period"]),
                declared_hours=int(context["declared_hours"]),
                history_items=history_items,
                previously_credited_hours=int(context["previously_credited_hours"]),
                rule=context.get("rule"),
                rule_version=context.get("rule_version"),
                reduction_claims=tuple(context.get("reduction_claims", [])),
                history_snapshot_id=context.get("history_snapshot_id"),
            )
        except (KeyError, TypeError, ValueError):
            return _inconclusive_recommendation("DADOS_INSUFICIENTES")
        return evaluate_curricular_recommendation(evaluation_input)

    def _append_audit_events(
        self,
        *,
        account: UserAccount,
        certificate_id: str,
        course_id: str,
        base_revision_id: str,
        target_certificate_id: str,
        target_revision_id: str,
        comparison_status: str,
        comparison_reason_code: str | None,
        recommendation_status: str,
        recommendation_reason_code: str | None,
        correlation_id: str,
    ) -> tuple[tuple[AuditEvent, AuditEvent], str, str]:
        detail = json.dumps(
            {
                "mechanism_id": "OV2-03-CMP-1",
                "base_revision_id": base_revision_id,
                "target_certificate_id": target_certificate_id,
                "target_revision_id": target_revision_id,
                "comparison_status": comparison_status,
                "comparison_reason_code": comparison_reason_code,
                "recommendation_status": recommendation_status,
                "recommendation_reason_code": recommendation_reason_code,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        events = (
            self._audit_service.prepare_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(account.user_id),
                    action_type=CALCULATION_EVENT,
                    detail=detail,
                    entity_type="SUBMITTED_CERTIFICATE",
                    entity_id=certificate_id,
                    course_id=course_id,
                    correlation_id=correlation_id,
                )
            ),
            self._audit_service.prepare_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(account.user_id),
                    action_type=RECOMMENDATION_EVENT,
                    detail=detail,
                    entity_type="SUBMITTED_CERTIFICATE",
                    entity_id=certificate_id,
                    course_id=course_id,
                    correlation_id=correlation_id,
                )
            ),
        )
        try:
            with psycopg.connect(self._database_dsn, row_factory=dict_row) as connection:
                snapshot_id = str(uuid4())
                snapshot = {
                    "schema_version": "OV2-04-EVIDENCE-1",
                    "base": {"certificate_id": certificate_id, "revision_id": base_revision_id},
                    "candidate": {"certificate_id": target_certificate_id, "revision_id": target_revision_id},
                    "comparison_evidence": {"status": comparison_status, "reason_code": comparison_reason_code},
                    "redundancy_recommendation": {"status": recommendation_status, "reason_code": recommendation_reason_code},
                    "correlation_id": correlation_id,
                    "actor_user_id": account.user_id,
                    "course_id": course_id,
                }
                canonical_snapshot = json.dumps(snapshot, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
                snapshot_digest = hashlib.sha256(canonical_snapshot).hexdigest()
                with connection.cursor() as cursor:
                    cursor.execute(
                        """INSERT INTO sgi_certificate_duplicate_evidence_snapshots
                        (snapshot_id, certificate_id, revision_id, candidate_certificate_id, candidate_revision_id,
                         sanitized_snapshot, digest_sha256, correlation_id, actor_user_id, course_id, created_at)
                        VALUES (%(snapshot_id)s,%(certificate_id)s,%(revision_id)s,%(candidate_certificate_id)s,%(candidate_revision_id)s,
                         %(snapshot)s,%(digest)s,%(correlation_id)s,%(actor)s,%(course_id)s,%(created_at)s)""",
                        {"snapshot_id": snapshot_id, "certificate_id": certificate_id, "revision_id": base_revision_id, "candidate_certificate_id": target_certificate_id, "candidate_revision_id": target_revision_id, "snapshot": json.dumps(snapshot), "digest": snapshot_digest, "correlation_id": correlation_id, "actor": account.user_id, "course_id": course_id, "created_at": datetime.now(UTC)},
                    )
                for event in events:
                    self._audit_writer.append_event_in_transaction(event, connection)
                connection.commit()
        except Exception as exc:
            raise ComparisonAuditPersistenceError(
                "A auditoria tecnica da comparacao nao pode ser persistida atomicamente."
            ) from exc
        return events, snapshot_id, snapshot_digest


def _inconclusive_recommendation(reason: str) -> dict[str, object]:
    return {
        "status": "INCONCLUSIVO",
        "reason_code": reason,
        "hours": None,
        "rule": None,
        "history_items_considered": [],
        "reduction_causes": [],
        "explanation": f"Calculo inconclusivo: {reason}.",
        "institutional_conclusion": False,
        "human_decision_pending": True,
    }


def _unique_limitations(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, str]] = []
    for item in items:
        key = (item["code"], item["message"])
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result
