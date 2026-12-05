from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import PurePath
from re import fullmatch

from backend.app.domain.academic import (
    Course,
    CurricularProgressStatus,
    CurricularRequirementNature,
    CurriculumGrade,
)


class InvalidCertificateMetadataError(ValueError):
    """Raised when certificate metadata does not satisfy SGI V0 rules."""


class InvalidCertificateFileError(ValueError):
    """Raised when an uploaded certificate file is not valid for SGI V0."""


class CertificateFileAlreadyAttachedError(InvalidCertificateFileError):
    """Raised when certificate metadata already has an attached file."""


class CertificateCollectionLimitError(InvalidCertificateFileError):
    """Raised when an evidence collection would exceed five active items."""


class CertificateIdempotencyConflictError(InvalidCertificateFileError):
    """Raised when an idempotency key is reused for another upload intention."""


class CertificateMetadataStatus(StrEnum):
    METADADOS_PREENCHIDOS = "METADADOS_PREENCHIDOS"


class CertificateDraftLifecycle(StrEnum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    CORRECTION = "CORRECTION"
    WITHDRAWN = "WITHDRAWN"


class CertificateVersionConflictError(ValueError):
    """Raised when a versioned mutation cannot safely be applied."""


class CertificateDraftStateError(ValueError):
    """Raised when draft lifecycle or submitted state denies a mutation."""


class CertificateSubmissionError(ValueError):
    """Raised when a certificate submission cannot be completed."""


class CertificateAlreadySubmittedError(CertificateSubmissionError):
    """Raised when metadata was already converted into a submitted certificate."""


class InvalidValidatorQueueAccessError(ValueError):
    """Raised when an account cannot access the validator queue."""


class InvalidValidatorQueueFilterError(ValueError):
    """Raised when validator queue filters do not satisfy SGI V0 rules."""


class InvalidCertificateDecisionError(ValueError):
    """Raised when a validator decision does not satisfy SGI V0 rules."""


class InvalidInstitutionalForwardingError(ValueError):
    """Raised when institutional forwarding data does not satisfy SGI V0 rules."""


class CertificateDocenteStatus(StrEnum):
    SUBMETIDO = "SUBMETIDO"
    EM_ANALISE = "EM_ANALISE"
    DEVOLVIDO_PARA_CORRECAO = "DEVOLVIDO_PARA_CORRECAO"
    VALIDADO = "VALIDADO"
    VALIDADO_PARCIAL = "VALIDADO_PARCIAL"
    RECUSADO = "RECUSADO"
    DUPLICADO = "DUPLICADO"
    REDUNDANTE = "REDUNDANTE"
    ARQUIVADO = "ARQUIVADO"


class CertificateInstitutionalStatus(StrEnum):
    SEM_ENCAMINHAMENTO_INSTITUCIONAL = "SEM_ENCAMINHAMENTO_INSTITUCIONAL"
    ENCAMINHADO_PARA_TRAMITACAO = "ENCAMINHADO_PARA_TRAMITACAO"
    AGUARDANDO_CONFIRMACAO_IDUFF = "AGUARDANDO_CONFIRMACAO_IDUFF"
    CONFIRMADO_ACADEMICAMENTE = "CONFIRMADO_ACADEMICAMENTE"


class ProjectCondition(StrEnum):
    COM_PROJETO = "COM_PROJETO"
    SEM_PROJETO = "SEM_PROJETO"
    DESCONHECIDO = "DESCONHECIDO"


class ScholarshipCondition(StrEnum):
    COM_BOLSA = "COM_BOLSA"
    SEM_BOLSA = "SEM_BOLSA"
    DESCONHECIDO = "DESCONHECIDO"


class AcademicTimelineAxis(StrEnum):
    DOCENTE = "DOCENTE"
    INSTITUCIONAL = "INSTITUCIONAL"


@dataclass(frozen=True, slots=True)
class CertificateMetadataSubtypeOption:
    subtype_id: str
    name: str


@dataclass(frozen=True, slots=True)
class CertificateMetadataCategoryOption:
    category_id: str
    name: str
    nature: CurricularRequirementNature
    requires_subtype: bool
    subtypes: tuple[str, ...]
    subtype_options: tuple[CertificateMetadataSubtypeOption, ...] = ()
    description: str | None = None
    rule_text: str = ""
    calculation_unit: str = "hora documentada"
    hours_per_unit: int | None = None
    semester_limit: int | None = None
    requires_unit_count: bool = False
    manual_review: bool = False


@dataclass(frozen=True, slots=True)
class CertificateMetadataOptions:
    status: CurricularProgressStatus
    course: Course | None
    grade: CurriculumGrade | None
    categories: tuple[CertificateMetadataCategoryOption, ...]


@dataclass(frozen=True, slots=True)
class CertificateMetadataDraft:
    metadata_id: str
    user_id: str
    profile_id: str
    course_id: str
    grade_id: str
    category_id: str
    category_nature: CurricularRequirementNature
    subtype: str | None
    activity_title: str
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    status: CertificateMetadataStatus
    created_at: datetime
    updated_at: datetime
    unit_count: int | None = None
    potential_hours: int | None = None
    potential_rule: str = ""
    version: int | None = None
    lifecycle_status: CertificateDraftLifecycle | None = None
    withdrawn_at: datetime | None = None
    project_condition: ProjectCondition | None = None
    project_name: str | None = None
    scholarship_condition: ScholarshipCondition | None = None


FINAL_CERTIFICATE_STATUSES = frozenset(
    {
        CertificateDocenteStatus.VALIDADO,
        CertificateDocenteStatus.VALIDADO_PARCIAL,
        CertificateDocenteStatus.RECUSADO,
    }
)


def draft_mutation_permissions(
    *, lifecycle: CertificateDraftLifecycle | None, submitted_status: CertificateDocenteStatus | None
) -> tuple[bool, bool]:
    if lifecycle is None or lifecycle == CertificateDraftLifecycle.WITHDRAWN:
        return False, False
    if submitted_status in FINAL_CERTIFICATE_STATUSES:
        return False, False
    if submitted_status == CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO:
        return True, True
    if submitted_status in {CertificateDocenteStatus.SUBMETIDO, CertificateDocenteStatus.EM_ANALISE}:
        return False, True
    if submitted_status is not None:
        return False, False
    return lifecycle == CertificateDraftLifecycle.DRAFT, False


@dataclass(frozen=True, slots=True)
class CertificateFileReference:
    file_id: str
    metadata_id: str
    user_id: str
    original_filename: str
    storage_reference: str
    content_hash_algorithm: str | None
    content_hash: str | None
    extension: str
    size_bytes: int
    mime_type: str
    uploaded_at: datetime
    draft_position: int | None = None
    detached_at: datetime | None = None
    idempotency_key: str | None = None
    request_fingerprint: str | None = None
    draft_version: int | None = None
    idempotent_replay: bool = False


@dataclass(frozen=True, slots=True)
class CertificateEvidenceFile:
    file_id: str
    position: int
    original_filename: str
    extension: str
    size_bytes: int
    mime_type: str
    uploaded_at: datetime


@dataclass(frozen=True, slots=True)
class SubmittedCertificate:
    certificate_id: str
    metadata_id: str
    file_id: str
    user_id: str
    profile_id: str
    course_id: str
    grade_id: str
    category_id: str
    category_nature: CurricularRequirementNature
    subtype: str | None
    docente_status: CertificateDocenteStatus
    institutional_status: CertificateInstitutionalStatus
    homologated_hours: int
    submitted_at: datetime
    withdrawn_at: datetime | None = None
    final_category_id: str | None = None
    final_subtype: str | None = None
    version: int | None = None
    academic_rule_version_id: str | None = None
    academic_rule_checksum: str | None = None
    academic_calculation_snapshot: dict[str, object] | None = None
    document_date: date | None = None
    deadline_policy_id: str | None = None
    deadline_policy_version: int | None = None
    deadline_months: int | None = None
    deadline_date: date | None = None
    submitted_outside_deadline: bool | None = None
    late_submission_justification: str | None = None
    revision_id: str | None = None
    revision_number: int = 1
    project_condition: ProjectCondition | None = None
    project_name: str | None = None
    scholarship_condition: ScholarshipCondition | None = None


@dataclass(frozen=True, slots=True)
class SubmittedCertificateSummary:
    certificate_id: str
    metadata_id: str
    file_id: str
    course_id: str
    grade_id: str
    category_id: str
    category_nature: CurricularRequirementNature
    subtype: str | None
    activity_title: str
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    original_filename: str
    docente_status: CertificateDocenteStatus
    institutional_status: CertificateInstitutionalStatus
    homologated_hours: int
    submitted_at: datetime
    withdrawn_at: datetime | None = None
    revision_id: str | None = None
    revision_number: int = 1
    project_condition: ProjectCondition | None = None
    project_name: str | None = None
    scholarship_condition: ScholarshipCondition | None = None
    files: tuple[CertificateEvidenceFile, ...] = ()


@dataclass(frozen=True, slots=True)
class ValidatorQueueCertificateSummary:
    certificate_id: str
    student_name: str
    student_enrollment: str
    course_name: str
    course_code: str
    grade_name: str
    category_id: str
    category_nature: CurricularRequirementNature
    subtype: str | None
    activity_title: str
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    docente_status: CertificateDocenteStatus
    institutional_status: CertificateInstitutionalStatus
    homologated_hours: int
    submitted_at: datetime
    revision_id: str | None = None
    revision_number: int = 1


@dataclass(frozen=True, slots=True)
class ValidatorCertificateDecisionHistoryEntry:
    status_type: str
    previous_value: CertificateDocenteStatus | None
    new_value: CertificateDocenteStatus
    responsible_name: str | None
    reason: str
    changed_at: datetime
    homologated_hours: int | None
    final_category_id: str | None = None
    final_subtype: str | None = None
    revision_id: str | None = None


@dataclass(frozen=True, slots=True)
class ValidatorCertificateInstitutionalForwarding:
    protocol_reference: str | None
    forwarded_at: date
    registered_at: datetime
    responsible_name: str | None


@dataclass(frozen=True, slots=True)
class ValidatorCertificateDetail:
    certificate_id: str
    student_name: str
    student_enrollment: str
    course_name: str
    course_code: str
    grade_name: str
    category_id: str
    category_nature: CurricularRequirementNature
    subtype: str | None
    activity_title: str
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    original_filename: str
    file_extension: str
    file_size_bytes: int
    file_mime_type: str
    file_uploaded_at: datetime
    file_available: bool
    docente_status: CertificateDocenteStatus
    institutional_status: CertificateInstitutionalStatus
    homologated_hours: int
    decision_justification: str | None
    decision_author_name: str | None
    decided_at: datetime | None
    decision_history: tuple[ValidatorCertificateDecisionHistoryEntry, ...]
    institutional_forwarding: ValidatorCertificateInstitutionalForwarding | None
    submitted_at: datetime
    withdrawn_at: datetime | None = None
    user_id: str = ""
    course_id: str = ""
    grade_id: str = ""
    proposed_category_id: str = ""
    proposed_subtype: str | None = None
    final_category_id: str | None = None
    final_subtype: str | None = None
    unit_count: int | None = None
    potential_hours: int | None = None
    potential_rule: str = ""
    maximum_allowed_hours: int | None = None
    final_category_options: tuple[CertificateMetadataCategoryOption, ...] = ()
    revision_id: str | None = None
    revision_number: int = 1
    project_condition: ProjectCondition | None = None
    project_name: str | None = None
    scholarship_condition: ScholarshipCondition | None = None
    files: tuple[CertificateEvidenceFile, ...] = ()


@dataclass(frozen=True, slots=True)
class CertificateRevision:
    revision_id: str
    certificate_id: str
    revision_number: int
    author_user_id: str
    submitted_at: datetime
    file_id: str
    original_filename: str
    activity_title: str
    category_id: str
    category_nature: CurricularRequirementNature
    subtype: str | None
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    project_condition: ProjectCondition
    project_name: str | None
    scholarship_condition: ScholarshipCondition
    academic_rule_version_id: str | None
    academic_rule_checksum: str | None
    academic_calculation_snapshot: dict[str, object] | None
    is_current: bool
    files: tuple[CertificateEvidenceFile, ...] = ()


@dataclass(frozen=True, slots=True)
class AcademicTimelineEntry:
    event_id: str
    certificate_id: str
    revision_id: str
    axis: AcademicTimelineAxis
    previous_state: str | None
    new_state: str
    author_user_id: str
    author_name: str | None
    reason: str | None
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class ValidatorCertificateFile:
    original_filename: str
    content: bytes
    mime_type: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class ValidatorCertificateDecision:
    docente_status: CertificateDocenteStatus
    homologated_hours: int
    justification: str
    final_category_id: str | None = None
    final_subtype: str | None = None


@dataclass(frozen=True, slots=True)
class ValidatorInstitutionalForwarding:
    protocol_reference: str | None
    forwarded_at: date


@dataclass(frozen=True, slots=True)
class ValidatorInstitutionalStatusUpdate:
    status: CertificateInstitutionalStatus


@dataclass(frozen=True, slots=True)
class CertificateBaseHourContribution:
    declared_hours: int
    approved_hours: int
    awaiting_confirmation_hours: int
    confirmed_hours: int
    refused_hours: int


@dataclass(frozen=True, slots=True)
class ValidatorQueueFilters:
    student: str | None = None
    reference_semester: str | None = None
    category_nature: CurricularRequirementNature | None = None
    grade: str | None = None
    docente_status: CertificateDocenteStatus | None = None
    institutional_status: CertificateInstitutionalStatus | None = None


VALIDATOR_CERTIFICATE_DECISION_STATUSES = frozenset(
    {
        CertificateDocenteStatus.VALIDADO,
        CertificateDocenteStatus.VALIDADO_PARCIAL,
        CertificateDocenteStatus.RECUSADO,
        CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO,
        CertificateDocenteStatus.DUPLICADO,
        CertificateDocenteStatus.REDUNDANTE,
        CertificateDocenteStatus.ARQUIVADO,
    }
)

VALIDATOR_INSTITUTIONAL_FOLLOW_UP_STATUSES = frozenset(
    {
        CertificateInstitutionalStatus.AGUARDANDO_CONFIRMACAO_IDUFF,
        CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE,
    }
)

HOUR_GENERATING_DOCENTE_STATUSES = frozenset(
    {
        CertificateDocenteStatus.VALIDADO,
        CertificateDocenteStatus.VALIDADO_PARCIAL,
    }
)

AWAITING_INSTITUTIONAL_CONFIRMATION_STATUSES = frozenset(
    {
        CertificateInstitutionalStatus.ENCAMINHADO_PARA_TRAMITACAO,
        CertificateInstitutionalStatus.AGUARDANDO_CONFIRMACAO_IDUFF,
    }
)

REFUSED_OR_CLOSED_WITHOUT_VALID_HOURS_STATUSES = frozenset(
    {
        CertificateDocenteStatus.RECUSADO,
        CertificateDocenteStatus.DUPLICADO,
        CertificateDocenteStatus.REDUNDANTE,
        CertificateDocenteStatus.ARQUIVADO,
    }
)


def calculate_certificate_base_hour_contribution(
    *,
    docente_status: CertificateDocenteStatus,
    institutional_status: CertificateInstitutionalStatus,
    declared_hours: int,
    homologated_hours: int,
) -> CertificateBaseHourContribution:
    approved_hours = (
        max(homologated_hours, 0)
        if docente_status in HOUR_GENERATING_DOCENTE_STATUSES
        else 0
    )
    awaiting_confirmation_hours = (
        approved_hours
        if institutional_status in AWAITING_INSTITUTIONAL_CONFIRMATION_STATUSES
        else 0
    )
    confirmed_hours = (
        approved_hours
        if institutional_status
        == CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
        else 0
    )
    refused_hours = (
        max(declared_hours, 0)
        if docente_status in REFUSED_OR_CLOSED_WITHOUT_VALID_HOURS_STATUSES
        else 0
    )

    return CertificateBaseHourContribution(
        declared_hours=max(declared_hours, 0),
        approved_hours=approved_hours,
        awaiting_confirmation_hours=awaiting_confirmation_hours,
        confirmed_hours=confirmed_hours,
        refused_hours=refused_hours,
    )


def validate_validator_certificate_decision(
    *,
    decision: str,
    homologated_hours: int | None,
    declared_hours: int,
    justification: str | None,
) -> ValidatorCertificateDecision:
    normalized_justification = normalize_validator_decision_justification(
        justification
    )
    try:
        docente_status = CertificateDocenteStatus(decision)
    except ValueError as exc:
        raise InvalidCertificateDecisionError(
            "Selecione uma decisão docente válida para o V0."
        ) from exc

    if docente_status not in VALIDATOR_CERTIFICATE_DECISION_STATUSES:
        raise InvalidCertificateDecisionError(
            "Selecione uma decisão docente final válida para o V0."
        )

    if docente_status == CertificateDocenteStatus.VALIDADO_PARCIAL:
        if homologated_hours is None:
            raise InvalidCertificateDecisionError(
                "Informe a carga horária homologada para validação parcial."
            )
        if homologated_hours < 1:
            raise InvalidCertificateDecisionError(
                "A carga horária homologada deve ser maior que zero."
            )
        if homologated_hours > declared_hours:
            raise InvalidCertificateDecisionError(
                "A carga horária homologada não pode exceder a carga declarada."
            )
        return ValidatorCertificateDecision(
            docente_status=docente_status,
            homologated_hours=homologated_hours,
            justification=normalized_justification,
        )

    if homologated_hours is not None:
        raise InvalidCertificateDecisionError(
            "Informe carga horária homologada apenas para validação parcial."
        )

    return ValidatorCertificateDecision(
        docente_status=docente_status,
        homologated_hours=(
            declared_hours
            if docente_status == CertificateDocenteStatus.VALIDADO
            else 0
        ),
        justification=normalized_justification,
    )


def validate_institutional_forwarding(
    *,
    protocol_reference: str | None,
    forwarded_at: str | None,
    today: date,
) -> ValidatorInstitutionalForwarding:
    return ValidatorInstitutionalForwarding(
        protocol_reference=normalize_optional_protocol_reference(protocol_reference),
        forwarded_at=normalize_forwarding_date(forwarded_at, today=today),
    )


def validate_institutional_status_update(
    *,
    status: str,
) -> ValidatorInstitutionalStatusUpdate:
    try:
        institutional_status = CertificateInstitutionalStatus(status)
    except ValueError as exc:
        raise InvalidInstitutionalForwardingError(
            "Selecione um status institucional válido para o V0."
        ) from exc

    if institutional_status not in VALIDATOR_INSTITUTIONAL_FOLLOW_UP_STATUSES:
        raise InvalidInstitutionalForwardingError(
            "Selecione um status institucional de acompanhamento válido."
        )

    return ValidatorInstitutionalStatusUpdate(status=institutional_status)


def normalize_optional_protocol_reference(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = " ".join(value.strip().split())
    if not normalized:
        return None
    if len(normalized) < 3:
        raise InvalidInstitutionalForwardingError(
            "Informe protocolo ou referência com pelo menos 3 caracteres."
        )
    if len(normalized) > 120:
        raise InvalidInstitutionalForwardingError(
            "Protocolo ou referência deve ter no máximo 120 caracteres."
        )
    return normalized


def normalize_forwarding_date(value: str | None, *, today: date) -> date:
    if value is None or not value.strip():
        return today
    normalized = value.strip()
    try:
        parsed_date = date.fromisoformat(normalized)
    except ValueError as exc:
        raise InvalidInstitutionalForwardingError(
            "Informe a data de encaminhamento no formato AAAA-MM-DD."
        ) from exc
    if parsed_date.year < 1950:
        raise InvalidInstitutionalForwardingError(
            "Informe uma data de encaminhamento válida."
        )
    if parsed_date > today:
        raise InvalidInstitutionalForwardingError(
            "A data de encaminhamento não pode ser futura."
        )
    return parsed_date


def normalize_validator_decision_justification(value: str | None) -> str:
    if value is None:
        raise InvalidCertificateDecisionError(
            "Informe a justificativa da decisão docente."
        )
    normalized = " ".join(value.strip().split())
    if not normalized:
        raise InvalidCertificateDecisionError(
            "Informe a justificativa da decisão docente."
        )
    if len(normalized) > 2000:
        raise InvalidCertificateDecisionError(
            "A justificativa da decisão docente deve ter no máximo 2000 caracteres."
        )
    return normalized


def normalize_required_text(value: str, field_name: str, max_length: int) -> str:
    normalized = " ".join(value.strip().split())
    if len(normalized) < 2:
        raise InvalidCertificateMetadataError(f"Informe {field_name}.")
    if len(normalized) > max_length:
        raise InvalidCertificateMetadataError(
            f"{field_name.capitalize()} deve ter no máximo {max_length} caracteres."
        )
    return normalized


def validate_project_and_scholarship(
    *,
    project_condition: str | None,
    project_name: str | None,
    scholarship_condition: str | None,
    allow_historical_unknown: bool = False,
) -> tuple[ProjectCondition, str | None, ScholarshipCondition]:
    try:
        normalized_project_condition = ProjectCondition(project_condition or "")
    except ValueError as exc:
        raise InvalidCertificateMetadataError(
            "Informe se a atividade possui vínculo com projeto."
        ) from exc
    try:
        normalized_scholarship_condition = ScholarshipCondition(
            scholarship_condition or ""
        )
    except ValueError as exc:
        raise InvalidCertificateMetadataError(
            "Informe se a atividade foi realizada com bolsa."
        ) from exc

    if not allow_historical_unknown and (
        normalized_project_condition is ProjectCondition.DESCONHECIDO
        or normalized_scholarship_condition is ScholarshipCondition.DESCONHECIDO
    ):
        raise InvalidCertificateMetadataError(
            "Condição desconhecida é reservada à preservação histórica."
        )

    if normalized_project_condition is ProjectCondition.COM_PROJETO:
        if project_name is None:
            raise InvalidCertificateMetadataError("Informe o nome do projeto.")
        normalized_project_name = normalize_required_text(
            project_name, "o nome do projeto", 160
        )
    else:
        if project_name is not None and project_name.strip():
            raise InvalidCertificateMetadataError(
                "Não informe projeto quando a condição for sem projeto."
            )
        normalized_project_name = None

    return (
        normalized_project_condition,
        normalized_project_name,
        normalized_scholarship_condition,
    )


def validate_activity_title(value: str) -> str:
    normalized = normalize_required_text(value, "o nome da atividade", 160)
    if len(normalized) < 3:
        raise InvalidCertificateMetadataError(
            "O nome da atividade deve ter pelo menos 3 caracteres."
        )
    return normalized


def validate_declared_hours(value: int) -> int:
    if value < 1 or value > 1000:
        raise InvalidCertificateMetadataError(
            "Informe uma carga horária declarada entre 1 e 1000 horas."
        )
    return value


def validate_realization_month(value: int) -> int:
    if value < 1 or value > 12:
        raise InvalidCertificateMetadataError("Informe um mês de realização válido.")
    return value


def validate_realization_year(value: int) -> int:
    current_year = datetime.now(UTC).year
    if value < 1950 or value > current_year + 1:
        raise InvalidCertificateMetadataError("Informe um ano de realização válido.")
    return value


def validate_reference_semester(value: str) -> str:
    normalized = value.strip()
    if fullmatch(r"\d{4}\.[12]", normalized) is None:
        raise InvalidCertificateMetadataError(
            "Informe o semestre de referência no formato AAAA.1 ou AAAA.2."
        )
    validate_realization_year(int(normalized[:4]))
    return normalized


def normalize_optional_validator_queue_text_filter(
    value: str | None,
    field_name: str,
    max_length: int = 80,
) -> str | None:
    if value is None:
        return None
    normalized = " ".join(value.strip().split())
    if not normalized:
        return None
    if len(normalized) < 2:
        raise InvalidValidatorQueueFilterError(
            f"Informe {field_name} com pelo menos 2 caracteres."
        )
    if len(normalized) > max_length:
        raise InvalidValidatorQueueFilterError(
            f"{field_name.capitalize()} deve ter no máximo {max_length} caracteres."
        )
    return normalized


def normalize_optional_validator_queue_reference_semester(
    value: str | None,
) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    try:
        return validate_reference_semester(normalized)
    except InvalidCertificateMetadataError as exc:
        raise InvalidValidatorQueueFilterError(str(exc)) from exc


ALLOWED_CERTIFICATE_FILE_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}

CERTIFICATE_FILE_MAX_BYTES = 2_000_000
CERTIFICATE_COLLECTION_MAX_FILES = 5


def validate_certificate_file(
    *,
    original_filename: str,
    content: bytes,
    declared_content_type: str | None,
    max_size_bytes: int,
) -> tuple[str, str, int]:
    filename = _normalize_original_filename(original_filename)
    extension = PurePath(filename).suffix.lower()
    if extension not in ALLOWED_CERTIFICATE_FILE_TYPES:
        raise InvalidCertificateFileError(
            "Envie um arquivo PDF, JPG, JPEG ou PNG como comprovante."
        )

    size_bytes = len(content)
    if size_bytes <= 0:
        raise InvalidCertificateFileError("Envie o arquivo comprobatório.")
    if size_bytes > max_size_bytes:
        raise InvalidCertificateFileError(
            "O arquivo comprobatório excede o tamanho máximo permitido."
        )

    expected_mime_type = ALLOWED_CERTIFICATE_FILE_TYPES[extension]
    if not _matches_file_signature(content, extension):
        raise InvalidCertificateFileError(
            "O conteúdo do arquivo não corresponde ao formato informado."
        )

    normalized_content_type = (declared_content_type or "").split(";")[0].strip().lower()
    if normalized_content_type and normalized_content_type != expected_mime_type:
        raise InvalidCertificateFileError(
            "O tipo informado do arquivo não corresponde ao formato aceito."
        )

    return filename, extension.removeprefix("."), size_bytes


def _normalize_original_filename(value: str) -> str:
    filename = PurePath(value.strip()).name
    if len(filename) < 3:
        raise InvalidCertificateFileError("Informe um nome de arquivo válido.")
    if len(filename) > 180:
        raise InvalidCertificateFileError(
            "O nome original do arquivo deve ter no máximo 180 caracteres."
        )
    return filename


def _matches_file_signature(content: bytes, extension: str) -> bool:
    if extension == ".pdf":
        return content.startswith(b"%PDF-")
    if extension == ".png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if extension in {".jpg", ".jpeg"}:
        return content.startswith(b"\xff\xd8\xff")
    return False
