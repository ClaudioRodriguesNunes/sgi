from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from backend.app.domain.accounts import UserAccount


class DuplicateDecisionError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class DuplicateDecisionResult:
    payload: dict[str, Any]
    replay: bool = False


class DuplicateDecisionService:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def decide(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        outcome: str,
        candidate_certificate_id: str,
        candidate_revision_id: str,
        justification: str,
        evidence_snapshot_id: str,
        evidence_snapshot_digest_sha256: str,
        if_match: str | None,
        idempotency_key: str | None,
        course_ids: tuple[str, ...],
        correlation_id: str,
    ) -> DuplicateDecisionResult:
        if not if_match:
            raise DuplicateDecisionError("PRECONDITION_REQUIRED", "If-Match é obrigatório.", 428)
        if not idempotency_key:
            raise DuplicateDecisionError("PRECONDITION_REQUIRED", "Idempotency-Key é obrigatório.", 428)
        if outcome not in {"CONFIRMADA", "AFASTADA"}:
            raise DuplicateDecisionError("INVALID_DUPLICATE_DECISION", "outcome deve ser CONFIRMADA ou AFASTADA.", 422)
        justification = " ".join(justification.split())
        if not 1 <= len(justification) <= 2000:
            raise DuplicateDecisionError("INVALID_DUPLICATE_DECISION", "justification deve ter entre 1 e 2000 caracteres.", 422)
        if len(evidence_snapshot_digest_sha256) != 64 or any(char not in "0123456789abcdef" for char in evidence_snapshot_digest_sha256):
            raise DuplicateDecisionError("EVIDENCE_MISMATCH", "Digest de evidência inválido.", 422)
        fingerprint = hashlib.sha256(json.dumps({"outcome": outcome, "candidate_certificate_id": candidate_certificate_id, "candidate_revision_id": candidate_revision_id, "justification": justification, "evidence_snapshot_id": evidence_snapshot_id, "evidence_snapshot_digest_sha256": evidence_snapshot_digest_sha256}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT * FROM sgi_certificate_duplicate_assessments WHERE author_user_id=%(author)s AND idempotency_key=%(key)s", {"author": account.user_id, "key": idempotency_key})
                previous = cursor.fetchone()
                if previous is not None:
                    if str(previous["payload_fingerprint"]) != fingerprint:
                        raise DuplicateDecisionError("IDEMPOTENCY_KEY_REUSED", "A chave de idempotência já foi usada com outro payload.")
                    return DuplicateDecisionResult(self._response_from_assessment(previous, account_name=account.name), replay=True)

                cursor.execute("""SELECT submitted.certificate_id, submitted.user_id, submitted.course_id, submitted.current_revision_id,
                    submitted.docente_status, submitted.institutional_status, submitted.homologated_hours,
                    submitted.decision_justification, submitted.decision_author_user_id, submitted.decided_at
                    FROM sgi_submitted_certificates submitted
                    INNER JOIN sgi_certificate_revisions revision ON revision.certificate_id=submitted.certificate_id AND revision.revision_id=submitted.current_revision_id
                    WHERE submitted.certificate_id=%(certificate_id)s AND submitted.course_id=ANY(%(course_ids)s) FOR UPDATE""", {"certificate_id": certificate_id, "course_ids": list(course_ids)})
                current = cursor.fetchone()
                if current is None:
                    raise DuplicateDecisionError("RESOURCE_NOT_FOUND", "Certificado não encontrado.", 404)
                expected_revision = str(if_match).strip().strip('"')
                if expected_revision.startswith("revision:"):
                    expected_revision = expected_revision[len("revision:"):]
                if expected_revision != str(current["current_revision_id"]):
                    raise DuplicateDecisionError("REVISION_PRECONDITION_FAILED", "A revisão corrente foi alterada.", 412)
                cursor.execute("SELECT user_id, course_id, current_revision_id, docente_status FROM sgi_submitted_certificates WHERE certificate_id=%(certificate_id)s AND course_id=ANY(%(course_ids)s)", {"certificate_id": candidate_certificate_id, "course_ids": list(course_ids)})
                candidate = cursor.fetchone()
                if candidate is None:
                    raise DuplicateDecisionError("RESOURCE_NOT_FOUND", "Candidato não encontrado.", 404)
                if candidate_certificate_id == certificate_id:
                    raise DuplicateDecisionError("CANDIDATE_MUST_DIFFER", "O candidato deve ser diferente do certificado analisado.", 422)
                if str(candidate["user_id"]) != str(current["user_id"]) or str(candidate["course_id"]) != str(current["course_id"]):
                    raise DuplicateDecisionError("RESOURCE_NOT_FOUND", "Candidato não encontrado.", 404)
                cursor.execute("SELECT 1 FROM sgi_certificate_revisions WHERE certificate_id=%(certificate_id)s AND revision_id=%(revision_id)s", {"certificate_id": candidate_certificate_id, "revision_id": candidate_revision_id})
                if cursor.fetchone() is None:
                    raise DuplicateDecisionError("RESOURCE_NOT_FOUND", "Revisão candidata não encontrada.", 404)
                cursor.execute("SELECT * FROM sgi_certificate_duplicate_assessments WHERE certificate_id=%(certificate_id)s AND revision_id=%(revision_id)s", {"certificate_id": certificate_id, "revision_id": current["current_revision_id"]})
                existing = cursor.fetchone()
                if existing is not None:
                    code = "DUPLICATE_DECISION_LOCKED" if existing["outcome"] == "CONFIRMADA" else "DUPLICATE_ASSESSMENT_EXISTS"
                    raise DuplicateDecisionError(code, "Já existe decisão de duplicidade para esta revisão.")
                if str(current["docente_status"]) not in {"SUBMETIDO", "EM_ANALISE"}:
                    raise DuplicateDecisionError("DECISION_STATE_CONFLICT", "O estado docente atual não permite nova decisão de duplicidade.")
                cursor.execute("""SELECT snapshot_id, certificate_id, revision_id, candidate_certificate_id, candidate_revision_id, course_id, digest_sha256
                    FROM sgi_certificate_duplicate_evidence_snapshots
                    WHERE snapshot_id=%(snapshot)s AND digest_sha256=%(digest)s AND certificate_id=%(certificate_id)s
                      AND revision_id=%(revision_id)s AND candidate_certificate_id=%(candidate_certificate_id)s
                      AND candidate_revision_id=%(candidate_revision_id)s AND actor_user_id=%(actor)s AND course_id=%(course_id)s""", {"snapshot": evidence_snapshot_id, "digest": evidence_snapshot_digest_sha256, "certificate_id": certificate_id, "revision_id": current["current_revision_id"], "candidate_certificate_id": candidate_certificate_id, "candidate_revision_id": candidate_revision_id, "actor": account.user_id, "course_id": current["course_id"]})
                if cursor.fetchone() is None:
                    raise DuplicateDecisionError("EVIDENCE_MISMATCH", "A evidência apresentada não corresponde ao ato.", 422)
                decided_at = datetime.now(UTC)
                assessment_id = str(uuid4())
                new_status = "DUPLICADO" if outcome == "CONFIRMADA" else str(current["docente_status"])
                new_hours = 0 if outcome == "CONFIRMADA" else int(current["homologated_hours"])
                original_certificate_id = candidate_certificate_id if outcome == "CONFIRMADA" else None
                original_revision_id = candidate_revision_id if outcome == "CONFIRMADA" else None
                cursor.execute("""INSERT INTO sgi_certificate_duplicate_assessments
                    (assessment_id, certificate_id, revision_id, candidate_certificate_id, candidate_revision_id,
                     original_certificate_id, original_revision_id, outcome, justification, author_user_id, course_id,
                     snapshot_id, evidence_digest_sha256, idempotency_key, payload_fingerprint, decided_at,
                     docente_status, institutional_status, homologated_hours)
                    VALUES (%(assessment_id)s,%(certificate_id)s,%(revision_id)s,%(candidate_certificate_id)s,%(candidate_revision_id)s,
                     %(original_certificate_id)s,%(original_revision_id)s,%(outcome)s,%(justification)s,%(author_user_id)s,%(course_id)s,
                     %(snapshot_id)s,%(digest)s,%(idempotency_key)s,%(fingerprint)s,%(decided_at)s,%(docente_status)s,%(institutional_status)s,%(hours)s)""", {"assessment_id": assessment_id, "certificate_id": certificate_id, "revision_id": current["current_revision_id"], "candidate_certificate_id": candidate_certificate_id, "candidate_revision_id": candidate_revision_id, "original_certificate_id": original_certificate_id, "original_revision_id": original_revision_id, "outcome": outcome, "justification": justification, "author_user_id": account.user_id, "course_id": current["course_id"], "snapshot_id": evidence_snapshot_id, "digest": evidence_snapshot_digest_sha256, "idempotency_key": idempotency_key, "fingerprint": fingerprint, "decided_at": decided_at, "docente_status": new_status, "institutional_status": current["institutional_status"], "hours": new_hours})
                if outcome == "CONFIRMADA":
                    cursor.execute("""UPDATE sgi_submitted_certificates SET docente_status='DUPLICADO', homologated_hours=0,
                        decision_justification=%(justification)s, decision_author_user_id=%(author)s, decided_at=%(decided_at)s
                        WHERE certificate_id=%(certificate_id)s""", {"justification": justification, "author": account.user_id, "decided_at": decided_at, "certificate_id": certificate_id})
                    cursor.execute("""INSERT INTO sgi_certificate_status_history
                        (history_id, certificate_id, status_type, previous_value, new_value, responsible_user_id, reason, changed_at, homologated_hours, revision_id)
                        VALUES (%(history_id)s,%(certificate_id)s,'docente',%(previous)s,'DUPLICADO',%(author)s,%(reason)s,%(changed_at)s,NULL,%(revision_id)s)""", {"history_id": str(uuid4()), "certificate_id": certificate_id, "previous": current["docente_status"], "author": account.user_id, "reason": justification, "changed_at": decided_at, "revision_id": current["current_revision_id"]})
                cursor.execute(
                    """INSERT INTO sgi_audit_events
                       (event_id, actor_kind, actor_user_id, occurred_at, action_type, detail,
                        entity_type, entity_id, course_id, result, correlation_id)
                       VALUES (%(event_id)s, 'USER', %(actor)s, %(occurred_at)s,
                               'DUPLICATE_DECISION_RECORDED', %(detail)s, 'certificate',
                               %(entity_id)s, %(course_id)s, %(result)s, %(correlation_id)s)""",
                    {
                        "event_id": str(uuid4()),
                        "actor": account.user_id,
                        "occurred_at": decided_at,
                        "detail": f"outcome={outcome};assessment_id={assessment_id};candidate_certificate_id={candidate_certificate_id};snapshot_id={evidence_snapshot_id}",
                        "entity_id": certificate_id,
                        "course_id": current["course_id"],
                        "result": outcome,
                        "correlation_id": correlation_id,
                    },
                )
                outbox_id = str(uuid4())
                task_id = str(uuid4())
                notification_key = f"sgi:duplicate:{assessment_id}"
                cursor.execute(
                    """INSERT INTO sgi_notification_outbox
                       (outbox_id, event_type, related_entity_type, related_entity_id,
                        course_id, recipient_user_id, channel, status, idempotency_key,
                        correlation_id, title, message, attempt_count, next_attempt_at,
                        created_at, updated_at, event_reason, academic_state, revision_id,
                        terminal_generation)
                       VALUES (%(outbox_id)s, 'DOCENTE_STATUS_CHANGED', 'submitted_certificate',
                               %(certificate_id)s, %(course_id)s, %(recipient)s, 'INTERNAL',
                               'PENDING', %(idempotency_key)s, %(correlation_id)s,
                               'Decisão de duplicidade registrada', %(message)s, 0,
                               %(now)s, %(now)s, %(now)s, %(reason)s, %(academic_state)s,
                               %(revision_id)s, 0)""",
                    {"outbox_id": outbox_id, "certificate_id": certificate_id, "course_id": current["course_id"], "recipient": current["user_id"], "idempotency_key": notification_key, "correlation_id": correlation_id, "message": f"Decisão de duplicidade {outcome.lower()} registrada para o certificado {certificate_id}.", "now": decided_at, "reason": justification[:300], "academic_state": new_status, "revision_id": current["current_revision_id"]},
                )
                cursor.execute(
                    """INSERT INTO sgi_task_queue
                       (task_id, task_type, idempotency_key, status, priority, attempt_count,
                        max_attempts, next_attempt_at, timeout_seconds, correlation_id,
                        related_entity_type, related_entity_id, course_id, metadata,
                        created_at, updated_at, failure_generation)
                       VALUES (%(task_id)s, 'DELIVER_INTERNAL_NOTIFICATION', %(task_key)s,
                               'PENDING', 100, 0, 3, %(now)s, 30, %(correlation_id)s,
                               'submitted_certificate', %(certificate_id)s, %(course_id)s,
                               %(metadata)s::jsonb, %(now)s, %(now)s, 0)""",
                    {"task_id": task_id, "task_key": f"sgi:task:duplicate:{assessment_id}", "now": decided_at, "correlation_id": correlation_id, "certificate_id": certificate_id, "course_id": current["course_id"], "metadata": json.dumps({"outbox_id": outbox_id, "event_type": "DOCENTE_STATUS_CHANGED", "revision_id": str(current["current_revision_id"])})},
                )
                connection.commit()
                result = {"assessment_id": assessment_id, "certificate_id": certificate_id, "revision_id": str(current["current_revision_id"]), "outcome": outcome, "candidate": {"certificate_id": candidate_certificate_id, "revision_id": candidate_revision_id}, "original": {"certificate_id": candidate_certificate_id, "revision_id": candidate_revision_id} if outcome == "CONFIRMADA" else None, "justification": justification, "author": {"user_id": account.user_id, "name": account.name}, "decided_at": decided_at.isoformat().replace("+00:00", "Z"), "evidence": {"snapshot_id": evidence_snapshot_id, "snapshot_digest_sha256": evidence_snapshot_digest_sha256, "comparison_correlation_id": correlation_id}, "docente_status": new_status, "institutional_status": str(current["institutional_status"]), "homologated_hours": new_hours}
                return DuplicateDecisionResult(result)

    @staticmethod
    def _response_from_assessment(row: dict[str, Any], *, account_name: str) -> dict[str, Any]:
        return {"assessment_id": str(row["assessment_id"]), "certificate_id": str(row["certificate_id"]), "revision_id": str(row["revision_id"]), "outcome": str(row["outcome"]), "candidate": {"certificate_id": str(row["candidate_certificate_id"]), "revision_id": str(row["candidate_revision_id"])}, "original": {"certificate_id": str(row["original_certificate_id"]), "revision_id": str(row["original_revision_id"])} if row.get("original_certificate_id") else None, "justification": str(row["justification"]), "author": {"user_id": str(row["author_user_id"]), "name": account_name}, "decided_at": row["decided_at"].astimezone(UTC).isoformat().replace("+00:00", "Z"), "evidence": {"snapshot_id": str(row["snapshot_id"]), "snapshot_digest_sha256": str(row["evidence_digest_sha256"]), "comparison_correlation_id": ""}, "docente_status": str(row["docente_status"]), "institutional_status": str(row["institutional_status"]), "homologated_hours": int(row["homologated_hours"])}
