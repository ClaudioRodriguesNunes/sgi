from __future__ import annotations

import hashlib
import json
from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Callable, Iterable, Mapping

from backend.app.domain.accounts import UserAccount
from backend.app.domain.authorization import Capability, AuthorizationDecision, AuthorizationRequest, decide_authorization


class RetentionPolicyState(StrEnum):
    APPROVED = "APROVADA"
    PROVISIONAL = "PROVISORIA"
    PENDING_INSTITUTIONAL = "PENDENTE_INSTITUCIONAL"


class RetentionArtifactClass(StrEnum):
    ORIGINAL = "arquivo_original"
    EXTRACTED_TEXT = "texto_extraido"
    DRAFT = "rascunho"
    OCR_TEMPORARY = "temporario_ocr"
    CSV = "csv"
    BACKUP = "backup"
    HISTORY = "historico_auditoria_evidencia"


BLOCKING_STATES = frozenset({"PENDING", "CORRECTION", "INCONSISTENT", "QUARANTINED"})


class RetentionError(RuntimeError):
    pass


class RetentionAuthorizationError(RetentionError):
    pass


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    version: str
    state: RetentionPolicyState
    rules: Mapping[str, Mapping[str, object]]

    @property
    def fingerprint(self) -> str:
        payload = {
            "version": self.version,
            "state": self.state.value,
            "rules": self.rules,
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class RetentionCandidate:
    reference: str
    artifact_class: RetentionArtifactClass
    state: str
    occurred_at: datetime | None = None
    last_activity_at: datetime | None = None
    owner_user_id: str | None = None
    course_id: str | None = None
    submitted: bool = False
    synthetic: bool = False
    pending_reason: str | None = None


@dataclass(frozen=True, slots=True)
class RetentionDecision:
    reference: str
    artifact_class: str
    eligible: bool
    action: str
    reason: str
    notice_due: bool = False
    already_absent: bool = False


@dataclass(frozen=True, slots=True)
class RetentionDryRun:
    reference_at: datetime
    policy_version: str
    policy_state: RetentionPolicyState
    policy_fingerprint: str
    decisions: tuple[RetentionDecision, ...]

    @property
    def counts(self) -> dict[str, int]:
        return {
            "total": len(self.decisions),
            "eligible": sum(item.eligible for item in self.decisions),
            "blocked": sum(not item.eligible for item in self.decisions),
            "notices": sum(item.notice_due for item in self.decisions),
        }

    def to_sanitized_dict(self) -> dict[str, object]:
        return {
            "reference_at_utc": self.reference_at.astimezone(UTC).isoformat(),
            "policy_version": self.policy_version,
            "policy_state": self.policy_state.value,
            "policy_fingerprint": self.policy_fingerprint,
            "counts": self.counts,
            "decisions": [
                {
                    "reference": item.reference,
                    "artifact_class": item.artifact_class,
                    "eligible": item.eligible,
                    "action": item.action,
                    "reason": item.reason,
                    "notice_due": item.notice_due,
                    "already_absent": item.already_absent,
                }
                for item in self.decisions
            ],
        }


@dataclass(frozen=True, slots=True)
class RetentionApplyResult:
    reference: str
    action: str
    audit_result: str


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _add_months(value: datetime, months: int) -> datetime:
    year = value.year + (value.month - 1 + months) // 12
    month = (value.month - 1 + months) % 12 + 1
    max_day = monthrange(year, month)[1]
    return value.replace(year=year, month=month, day=min(value.day, max_day))


class RetentionService:
    """Deterministic retention planner with an explicit destructive-operation gate."""

    def __init__(
        self,
        policy: RetentionPolicy,
        *,
        delete_reference: Callable[[str, RetentionArtifactClass], bool] | None = None,
        audit: Callable[[RetentionCandidate, str, str], None] | None = None,
    ) -> None:
        self._policy = policy
        self._delete_reference = delete_reference or (lambda _reference, _kind: False)
        self._audit = audit or (lambda _candidate, _action, _result: None)

    def dry_run(
        self,
        candidates: Iterable[RetentionCandidate],
        *,
        reference_at: datetime,
        automatic_text: bool = True,
    ) -> RetentionDryRun:
        now = _as_utc(reference_at)
        decisions = tuple(
            sorted(
                (self._decide(candidate, now=now, automatic_text=automatic_text) for candidate in candidates),
                key=lambda item: (item.artifact_class, item.reference),
            )
        )
        return RetentionDryRun(
            reference_at=now,
            policy_version=self._policy.version,
            policy_state=self._policy.state,
            policy_fingerprint=self._policy.fingerprint,
            decisions=decisions,
        )

    def apply(
        self,
        dry_run: RetentionDryRun,
        candidates: Mapping[str, RetentionCandidate],
        *,
        actor: UserAccount,
        granted_capabilities: frozenset[Capability],
        gate_b_approved: bool = False,
        allow_synthetic: bool = False,
    ) -> tuple[RetentionApplyResult, ...]:
        self._require_retention_authority(actor, granted_capabilities)
        if dry_run.policy_fingerprint != self._policy.fingerprint:
            raise RetentionError("O fingerprint da política não corresponde ao dry-run.")
        if self._policy.state is not RetentionPolicyState.APPROVED:
            raise RetentionAuthorizationError("Política provisória ou pendente não autoriza exclusão real.")
        results: list[RetentionApplyResult] = []
        for decision in dry_run.decisions:
            if not decision.eligible:
                continue
            candidate = candidates.get(decision.reference)
            if candidate is None:
                raise RetentionError("O candidato do dry-run não está disponível para aplicação.")
            if not candidate.synthetic and not gate_b_approved:
                raise RetentionAuthorizationError("Gate B é obrigatório para descarte real.")
            if candidate.synthetic and not allow_synthetic and not gate_b_approved:
                raise RetentionAuthorizationError("O descarte sintético precisa ser explicitamente habilitado.")
            deleted = self._delete_reference(candidate.reference, candidate.artifact_class)
            action = "DISCARDED" if deleted else "ALREADY_ABSENT"
            audit_result = "APPLIED" if deleted else "IDEMPOTENT_NOOP"
            self._audit(candidate, action, audit_result)
            results.append(RetentionApplyResult(candidate.reference, action, audit_result))
        return tuple(results)

    def _decide(self, candidate: RetentionCandidate, *, now: datetime, automatic_text: bool) -> RetentionDecision:
        if candidate.pending_reason:
            return RetentionDecision(candidate.reference, candidate.artifact_class.value, False, "PRESERVE", candidate.pending_reason)
        if candidate.state in BLOCKING_STATES or candidate.artifact_class in {RetentionArtifactClass.BACKUP, RetentionArtifactClass.HISTORY}:
            return RetentionDecision(candidate.reference, candidate.artifact_class.value, False, "PRESERVE", "STATE_OR_CLASS_PROTECTED")
        if self._policy.state is not RetentionPolicyState.APPROVED:
            return RetentionDecision(candidate.reference, candidate.artifact_class.value, False, "DRY_RUN_ONLY", "POLICY_NOT_APPROVED")
        event = candidate.occurred_at or candidate.last_activity_at
        if event is None:
            return RetentionDecision(candidate.reference, candidate.artifact_class.value, False, "PRESERVE", "MISSING_REFERENCE_EVENT")
        event = _as_utc(event)
        if candidate.artifact_class is RetentionArtifactClass.ORIGINAL:
            eligible_states = {"CONFIRMED", "REJECTED_FINAL", "CANCELLED", "WITHDRAWN"}
            eligible = candidate.state in eligible_states and now >= _add_months(event, 6)
            return self._decision(candidate, eligible, "ORIGINAL_AFTER_SIX_MONTHS", now, _add_months(event, 6))
        if candidate.artifact_class is RetentionArtifactClass.EXTRACTED_TEXT:
            months = 4 * 12 if automatic_text and candidate.state == "CONFIRMED" else 6
            if not automatic_text and candidate.state == "CONFIRMED":
                months = 12
            eligible = candidate.state in {"CONFIRMED", "REJECTED_FINAL", "CANCELLED", "WITHDRAWN"} and now >= _add_months(event, months)
            return self._decision(candidate, eligible, f"TEXT_AFTER_{months}_MONTHS", now, _add_months(event, months))
        if candidate.artifact_class is RetentionArtifactClass.DRAFT:
            eligible = not candidate.submitted and candidate.state == "NEVER_SUBMITTED" and now >= _add_months(event, 12)
            notice_at = _add_months(event, 12) - timedelta(days=30)
            notice_due = candidate.state == "NEVER_SUBMITTED" and not candidate.submitted and notice_at <= now < _add_months(event, 12)
            decision = self._decision(candidate, eligible, "DRAFT_AFTER_TWELVE_MONTHS", now, _add_months(event, 12))
            return RetentionDecision(
                reference=decision.reference,
                artifact_class=decision.artifact_class,
                eligible=decision.eligible,
                action=decision.action,
                reason=decision.reason,
                notice_due=notice_due,
                already_absent=decision.already_absent,
            )
        if candidate.artifact_class is RetentionArtifactClass.OCR_TEMPORARY:
            return self._decision(candidate, candidate.state in {"COMPLETED", "FAILED", "CANCELLED"}, "OCR_TERMINAL", now, event)
        if candidate.artifact_class is RetentionArtifactClass.CSV:
            return self._decision(candidate, now >= _add_months(event, 0) and (now - event).total_seconds() >= 24 * 3600, "CSV_AFTER_24_HOURS", now, event + timedelta(hours=24))
        return RetentionDecision(candidate.reference, candidate.artifact_class.value, False, "PRESERVE", "UNSUPPORTED_CLASS")

    @staticmethod
    def _decision(candidate, eligible: bool, reason: str, now: datetime, due_at: datetime) -> RetentionDecision:
        return RetentionDecision(
            reference=candidate.reference,
            artifact_class=candidate.artifact_class.value,
            eligible=eligible,
            action="DISCARD" if eligible else "PRESERVE",
            reason=reason if eligible else f"{reason}_NOT_DUE",
        )

    @staticmethod
    def _require_retention_authority(actor: UserAccount, granted_capabilities: frozenset[Capability]) -> None:
        decision = decide_authorization(
            AuthorizationRequest(
                actor=actor,
                required_capability=Capability.MANAGE_RETENTION,
                granted_capabilities=granted_capabilities,
            )
        )
        if decision is not AuthorizationDecision.ALLOW:
            raise RetentionAuthorizationError("Conta sem MANAGE_RETENTION.")


DEFAULT_RETENTION_RULES: dict[str, dict[str, object]] = {
    RetentionArtifactClass.ORIGINAL.value: {"months": 6},
    RetentionArtifactClass.EXTRACTED_TEXT.value: {"manual_months": 12, "automatic_months": 48},
    RetentionArtifactClass.DRAFT.value: {"months": 12, "notice_days": 30},
    RetentionArtifactClass.OCR_TEMPORARY.value: {"terminal": True},
    RetentionArtifactClass.CSV.value: {"hours": 24},
    RetentionArtifactClass.BACKUP.value: {"state": RetentionPolicyState.PENDING_INSTITUTIONAL.value},
    RetentionArtifactClass.HISTORY.value: {"preserve": True},
}


def default_retention_policy(state: RetentionPolicyState = RetentionPolicyState.APPROVED) -> RetentionPolicy:
    return RetentionPolicy(version="ov2-11-retention-v1", state=state, rules=DEFAULT_RETENTION_RULES)
