from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from re import fullmatch


class DuplicateEnrollmentError(ValueError):
    """Raised when an enrollment number already belongs to another student."""


class InvalidAcademicProfileError(ValueError):
    """Raised when academic profile data does not satisfy SGI V0 rules."""


class AcademicStatus(StrEnum):
    ATIVO = "ATIVO"
    TRANCADO = "TRANCADO"
    FORMADO = "FORMADO"
    CANCELADO = "CANCELADO"


class CurricularRequirementNature(StrEnum):
    AC = "AC"
    ACEX = "ACEX"


class CurricularRuleLimitType(StrEnum):
    OCCURRENCE = "OCCURRENCE"
    SEMESTER = "SEMESTER"
    TOTAL_CATEGORY = "TOTAL_CATEGORY"
    EQUIVALENCE = "EQUIVALENCE"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class CurricularRuleLimitUnit(StrEnum):
    HOURS = "HOURS"
    UNIT = "UNIT"


class CurricularProgressStatus(StrEnum):
    SEM_PERFIL_ACADEMICO = "SEM_PERFIL_ACADEMICO"
    SEM_REGRA_CURRICULAR = "SEM_REGRA_CURRICULAR"
    SEM_PROGRESSO = "SEM_PROGRESSO"
    COM_PROGRESSO = "COM_PROGRESSO"


class AcademicCatalogState(StrEnum):
    DRAFT = "DRAFT"
    INACTIVE = "INACTIVE"
    ACTIVE = "ACTIVE"


class GradeSuccessionState(StrEnum):
    PREPARATION = "PREPARATION"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    INACTIVE = "INACTIVE"
    REMOVED = "REMOVED"
    LEGACY_UNCLASSIFIED = "LEGACY_UNCLASSIFIED"


class AcademicRuleVersionStatus(StrEnum):
    PENDING_REVIEW = "PENDING_REVIEW"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    PENDING_ACTIVATION = "PENDING_ACTIVATION"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    INACTIVE = "INACTIVE"


class AcademicActivityVersionStatus(StrEnum):
    """Lifecycle for the new, independently versioned academic activity."""

    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    INACTIVE = "INACTIVE"


class AcademicActivityLegacyCompatibilityStatus(StrEnum):
    """A legacy record is preserved until a later PO can classify it safely."""

    PRESERVED_UNMAPPED = "PRESERVED_UNMAPPED"
    PENDING_CLASSIFICATION = "PENDING_CLASSIFICATION"


@dataclass(frozen=True, slots=True)
class SubmissionDeadlinePolicy:
    policy_id: str
    course_id: str
    months: int
    version_number: int
    effective_from: datetime
    configured_by: str
    configured_at: datetime


@dataclass(frozen=True, slots=True)
class SubmissionDeadlineAssessment:
    document_date: date
    submitted_at: datetime
    deadline_date: date
    outside_deadline: bool
    policy_id: str
    policy_version: int
    months: int


@dataclass(frozen=True, slots=True)
class CurriculumMigrationRecord:
    migration_id: str
    student_user_id: str
    course_id: str
    previous_grade_id: str
    new_grade_id: str
    justification: str
    performed_by: str
    performed_at: datetime


@dataclass(frozen=True, slots=True)
class Course:
    course_id: str
    name: str
    code: str
    active: bool
    administrative_status: AcademicCatalogState = AcademicCatalogState.ACTIVE
    version: int = 1
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CurriculumGrade:
    grade_id: str
    course_id: str
    name: str
    active: bool
    admission_year_start: int | None = None
    admission_year_end: int | None = None
    administrative_status: AcademicCatalogState = AcademicCatalogState.ACTIVE
    version: int = 1
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AcademicProfile:
    profile_id: str
    user_id: str
    course_id: str
    grade_id: str
    enrollment: str
    current_period: int
    academic_status: AcademicStatus
    admission_year: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CurricularRequirement:
    requirement_id: str
    grade_id: str
    nature: CurricularRequirementNature
    required_hours: int
    mandatory: bool
    active: bool


@dataclass(frozen=True, slots=True)
class ActivitySubcategory:
    subcategory_id: str
    course_id: str
    category_id: str
    name: str
    description: str | None
    active: bool
    grade_id: str | None = None
    administrative_status: AcademicCatalogState = AcademicCatalogState.ACTIVE
    version: int = 1
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ActivityCategory:
    category_id: str
    course_id: str
    name: str
    nature: CurricularRequirementNature
    description: str | None
    active: bool
    requires_manual_review: bool
    subcategories: tuple[ActivitySubcategory, ...]
    grade_id: str | None = None
    administrative_status: AcademicCatalogState = AcademicCatalogState.ACTIVE
    version: int = 1
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AcademicActivityTaxonomy:
    """Institutional taxonomy used by the V22 activity-version aggregate."""

    taxonomy_id: str
    course_id: str
    parent_taxonomy_id: str | None
    name: str
    active: bool


@dataclass(frozen=True, slots=True)
class CurricularRule:
    rule_id: str
    course_id: str
    grade_id: str
    nature: CurricularRequirementNature
    category_id: str
    subtype: str | None
    admission_year_start: int | None
    admission_year_end: int | None
    limit_type: CurricularRuleLimitType
    limit_hours: int
    limit_unit: CurricularRuleLimitUnit
    requires_formal_proof: bool
    allows_unlisted: bool
    active: bool
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    requires_manual_review: bool = False
    administrative_status: AcademicCatalogState = AcademicCatalogState.ACTIVE
    version: int = 1
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CurriculumGradeSuccession:
    succession_id: str
    course_id: str
    source_grade_id: str
    source_grade_name: str
    target_grade_id: str
    target_grade_name: str
    effective_from: date
    effective_to: date | None
    source_reference: str
    active: bool
    created_at: datetime
    state: GradeSuccessionState = GradeSuccessionState.LEGACY_UNCLASSIFIED
    state_version: int = 1
    submitted_at: datetime | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    inactivated_by: str | None = None
    inactivated_at: datetime | None = None
    removed_by: str | None = None
    removed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CurriculumGradeSuccessionEvent:
    event_id: str
    succession_id: str
    course_id: str
    source_grade_id: str
    target_grade_id: str
    event_type: str
    previous_state: GradeSuccessionState | None
    new_state: GradeSuccessionState
    snapshot: dict[str, object]
    actor_user_id: str
    state_version: int
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class AcademicActivity:
    """Structural AC owned by a grade; it is not a legacy AC/ACEX nature."""

    activity_id: str
    course_id: str
    grade_id: str
    name: str
    description: str | None
    required_hours: int
    state: AcademicCatalogState
    created_by: str
    created_at: datetime
    version: int = 1
    approved_by: str | None = None
    approved_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AcademicActivityVersion:
    activity_version_id: str
    activity_id: str
    version_number: int
    status: AcademicActivityVersionStatus
    checksum: str
    canonical_content: dict[str, object]
    effective_from: datetime
    effective_to: datetime | None
    authored_by: str
    authored_at: datetime
    state_version: int = 1


@dataclass(frozen=True, slots=True)
class AcademicActivityItem:
    item_id: str
    activity_version_id: str
    taxonomy_id: str | None
    name: str
    description: str | None
    rules: tuple["AcademicActivityRule", ...] = ()


@dataclass(frozen=True, slots=True)
class AcademicActivityRule:
    activity_rule_id: str
    item_id: str
    rule_kind: str
    rule_content: dict[str, object]


@dataclass(frozen=True, slots=True)
class AcademicActivityGlobalRule:
    global_rule_id: str
    activity_version_id: str
    rule_kind: str
    rule_content: dict[str, object]


@dataclass(frozen=True, slots=True)
class AcademicActivityCatalog:
    activity: AcademicActivity
    version: AcademicActivityVersion | None
    items: tuple[AcademicActivityItem, ...]
    global_rules: tuple[AcademicActivityGlobalRule, ...]


def validate_academic_activity_name(name: str) -> str:
    normalized = name.strip()
    if not normalized:
        raise ValueError("O nome da atividade complementar é obrigatório.")
    if len(normalized) > 160:
        raise ValueError("O nome da atividade complementar deve ter no máximo 160 caracteres.")
    return normalized


def validate_academic_activity_required_hours(required_hours: int) -> int:
    if required_hours < 0:
        raise ValueError("A carga horária exigida não pode ser negativa.")
    return required_hours


@dataclass(frozen=True, slots=True)
class AcademicRuleVersion:
    rule_version_id: str
    course_id: str
    grade_id: str
    version_number: int
    checksum: str
    canonical_content: dict[str, object]
    effective_from: datetime
    effective_to: datetime | None
    status: AcademicRuleVersionStatus
    approved_by: str | None
    approved_at: datetime | None
    state_version: int = 1
    activated_by: str | None = None
    activated_at: datetime | None = None
    superseded_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AcademicCatalogHistoryEntry:
    history_id: str
    entity_type: str
    entity_id: str
    course_id: str | None
    grade_id: str | None
    action: str
    version: int
    actor_user_id: str
    occurred_at: datetime
    before_state: dict[str, object] | None
    after_state: dict[str, object] | None


@dataclass(frozen=True, slots=True)
class ValidatorCourseAssignment:
    assignment_id: str
    user_id: str
    course_id: str
    can_parameterize_rules: bool
    active: bool
    created_at: datetime
    updated_at: datetime
    valid_from: datetime | None = None
    valid_to: datetime | None = None


@dataclass(frozen=True, slots=True)
class CurricularProgress:
    nature: CurricularRequirementNature
    required_hours: int
    computed_hours: int
    missing_hours: int
    mandatory: bool


@dataclass(frozen=True, slots=True)
class StudentCurricularContext:
    status: CurricularProgressStatus
    course: Course | None
    grade: CurriculumGrade | None
    academic_status: AcademicStatus | None
    admission_year: int | None
    current_period: int | None
    progress: tuple[CurricularProgress, ...]


def normalize_enrollment(enrollment: str) -> str:
    return enrollment.strip().upper().replace(" ", "")


def validate_enrollment(enrollment: str) -> str:
    normalized = normalize_enrollment(enrollment)
    if not 3 <= len(normalized) <= 32:
        raise InvalidAcademicProfileError("Informe uma matrícula entre 3 e 32 caracteres.")
    if fullmatch(r"[A-Z0-9./-]+", normalized) is None:
        raise InvalidAcademicProfileError(
            "A matrícula deve usar apenas letras, números, ponto, barra ou hífen."
        )
    return normalized


def validate_current_period(current_period: int) -> int:
    if current_period < 1 or current_period > 20:
        raise InvalidAcademicProfileError("Informe um período atual entre 1 e 20.")
    return current_period


def validate_admission_year(admission_year: int) -> int:
    current_year = datetime.now(UTC).year
    if admission_year < 1950 or admission_year > current_year + 1:
        raise InvalidAcademicProfileError("Informe um ano de ingresso válido.")
    return admission_year
