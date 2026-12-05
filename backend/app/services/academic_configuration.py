from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime

from backend.app.domain.academic import (
    AcademicRuleVersionStatus,
    SubmissionDeadlineAssessment,
    SubmissionDeadlinePolicy,
)


DEFAULT_SUBMISSION_DEADLINE_MONTHS = 6


class AcademicConfigurationError(ValueError):
    """Base error for course-configuration invariants."""


class InvalidDocumentDateError(AcademicConfigurationError):
    """The documentary date is absent, invalid, or inconsistent."""


class LateSubmissionJustificationRequiredError(AcademicConfigurationError):
    """A late submission must carry an explicit student justification."""


class CurriculumMigrationUnavailableError(AcademicConfigurationError):
    """Definitive curriculum migration is closed while normative gates are open."""


class InvalidConfigurationTransitionError(AcademicConfigurationError):
    """The requested lifecycle transition is not allowed."""


@dataclass(frozen=True, slots=True)
class ConfigurationTransition:
    source: AcademicRuleVersionStatus
    target: AcademicRuleVersionStatus


_ALLOWED_TRANSITIONS = frozenset(
    {
        ConfigurationTransition(
            AcademicRuleVersionStatus.PENDING_REVIEW,
            AcademicRuleVersionStatus.PENDING_ACTIVATION,
        ),
        ConfigurationTransition(
            AcademicRuleVersionStatus.PENDING_REVIEW,
            AcademicRuleVersionStatus.CHANGES_REQUESTED,
        ),
        ConfigurationTransition(
            AcademicRuleVersionStatus.CHANGES_REQUESTED,
            AcademicRuleVersionStatus.PENDING_REVIEW,
        ),
        ConfigurationTransition(
            AcademicRuleVersionStatus.PENDING_ACTIVATION,
            AcademicRuleVersionStatus.ACTIVE,
        ),
        ConfigurationTransition(
            AcademicRuleVersionStatus.ACTIVE,
            AcademicRuleVersionStatus.SUPERSEDED,
        ),
        ConfigurationTransition(
            AcademicRuleVersionStatus.ACTIVE,
            AcademicRuleVersionStatus.INACTIVE,
        ),
    }
)


def add_calendar_months(value: date, months: int) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise InvalidDocumentDateError("Informe uma data documental valida.")
    if months < 1 or months > 120:
        raise AcademicConfigurationError("O prazo deve estar entre 1 e 120 meses.")
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, monthrange(year, month)[1])
    return date(year, month, day)


def assess_submission_deadline(
    *,
    document_date: date | None,
    submitted_at: datetime,
    policy: SubmissionDeadlinePolicy,
    late_justification: str | None,
) -> SubmissionDeadlineAssessment:
    if document_date is None:
        raise InvalidDocumentDateError(
            "A data documental do certificado e obrigatoria e nao pode ser inferida."
        )
    if submitted_at.tzinfo is None or submitted_at.utcoffset() is None:
        raise AcademicConfigurationError("O instante de submissao deve conter fuso horario.")
    submitted_at = submitted_at.astimezone(UTC)
    if document_date > submitted_at.date():
        raise InvalidDocumentDateError(
            "A data documental nao pode ser posterior a submissao."
        )
    deadline = add_calendar_months(document_date, policy.months)
    outside = submitted_at.date() > deadline
    if outside and not (late_justification or "").strip():
        raise LateSubmissionJustificationRequiredError(
            "Informe uma justificativa para a submissao fora do prazo."
        )
    return SubmissionDeadlineAssessment(
        document_date=document_date,
        submitted_at=submitted_at,
        deadline_date=deadline,
        outside_deadline=outside,
        policy_id=policy.policy_id,
        policy_version=policy.version_number,
        months=policy.months,
    )


def require_allowed_configuration_transition(
    source: AcademicRuleVersionStatus, target: AcademicRuleVersionStatus
) -> None:
    if ConfigurationTransition(source, target) not in _ALLOWED_TRANSITIONS:
        raise InvalidConfigurationTransitionError(
            f"Transicao de configuracao nao permitida: {source.value} -> {target.value}."
        )


def require_definitive_curriculum_migration_available() -> None:
    """Fail closed until GAT-V1-001 and GAT-V1-002 have approved evidence."""
    raise CurriculumMigrationUnavailableError(
        "Migracao curricular definitiva indisponivel: vigencia e marco 2023.1 "
        "ainda aguardam fonte normativa e decisao humana."
    )
