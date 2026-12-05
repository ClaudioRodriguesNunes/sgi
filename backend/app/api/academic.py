from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from collections.abc import Callable
from typing import Literal, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.api.auth import get_current_account
from backend.app.domain.academic import (
    AcademicActivity,
    AcademicActivityCatalog,
    AcademicActivityGlobalRule,
    AcademicActivityItem,
    AcademicActivityRule,
    AcademicActivityVersion,
    AcademicActivityVersionStatus,
    AcademicActivityTaxonomy,
    AcademicCatalogHistoryEntry,
    AcademicCatalogState,
    AcademicRuleVersion,
    AcademicRuleVersionStatus,
    AcademicProfile,
    AcademicStatus,
    Course,
    ActivityCategory,
    ActivitySubcategory,
    CurricularProgress,
    CurricularProgressStatus,
    CurricularRequirement,
    CurricularRequirementNature,
    CurricularRule,
    CurricularRuleLimitType,
    CurricularRuleLimitUnit,
    CurriculumGrade,
    CurriculumGradeSuccessionEvent,
    GradeSuccessionState,
    DuplicateEnrollmentError,
    InvalidAcademicProfileError,
    StudentCurricularContext,
    ValidatorCourseAssignment,
)
from backend.app.domain.academic_binding import (
    AcademicBinding,
    AcademicBindingStatus,
    CurriculumMigrationRequest,
    CurriculumMigrationStatus,
)
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.domain.notifications import NotificationEvent, NotificationEventType
from backend.app.domain.certificates import (
    AcademicTimelineEntry,
    CertificateAlreadySubmittedError,
    CertificateCollectionLimitError,
    CertificateDocenteStatus,
    CertificateFileAlreadyAttachedError,
    CertificateFileReference,
    CertificateIdempotencyConflictError,
    CertificateInstitutionalStatus,
    CertificateMetadataCategoryOption,
    CertificateMetadataDraft,
    CertificateMetadataOptions,
    CertificateSubmissionError,
    CertificateVersionConflictError,
    CertificateDraftStateError,
    InvalidCertificateDecisionError,
    InvalidCertificateFileError,
    InvalidCertificateMetadataError,
    InvalidInstitutionalForwardingError,
    InvalidValidatorQueueAccessError,
    InvalidValidatorQueueFilterError,
    SubmittedCertificate,
    CertificateRevision,
    SubmittedCertificateSummary,
    ValidatorCertificateDetail,
    ValidatorCertificateFile,
    ValidatorQueueCertificateSummary,
    ValidatorQueueFilters,
)
from backend.app.services.academic_profile import (
    AcademicProfileService,
    UpsertAcademicProfileCommand,
)
from backend.app.services.academic_configuration import AcademicConfigurationError
from backend.app.services.academic_catalog import (
    AcademicCatalogConflictError,
    AcademicGradeSuccessionDomainConflictError,
    AcademicGradeSuccessionUniquenessError,
    AcademicCatalogNotFoundError,
    AcademicCatalogPermissionError,
    AcademicCatalogService,
    CategoryCommand,
    CourseCommand,
    GradeCommand,
    GradeSuccessionCommand,
    InvalidAcademicCatalogError,
    RuleCommand,
    RequirementCommand,
    SubcategoryCommand,
)
from backend.app.services.academic_rule_versions import (
    AcademicRuleVersionConflictError,
    AcademicRuleVersionNotFoundError,
    AcademicRuleVersionPermissionError,
    AcademicRuleVersionService,
    ConfigureSubmissionDeadlineCommand,
    InvalidAcademicRuleVersionError,
    PublishAcademicRuleVersionCommand,
)
from backend.app.services.academic_binding import (
    AcademicBindingNotFoundError,
    AcademicBindingPermissionError,
    AcademicBindingService,
    ConfirmBindingCommand,
    CurriculumMigrationNotFoundError,
    InvalidAcademicBindingError,
    InvalidCurriculumMigrationError,
    RequestCurriculumMigrationCommand,
    SubmitEnrollmentCommand,
)
from backend.app.services.academic_activity_catalog import (
    AcademicActivityCatalogDomainConflictError,
    AcademicActivityCatalogNotFoundError,
    AcademicActivityCatalogPermissionError,
    AcademicActivityCatalogPreconditionError,
    AcademicActivityCatalogService,
    AcademicActivityCatalogUniquenessError,
    AcademicActivityCommand,
    AcademicActivityGlobalRuleCommand,
    AcademicActivityItemCommand,
    AcademicActivityRuleCommand,
    AcademicActivityVersionCommand,
    AcademicRuleDefinition,
    InvalidAcademicActivityCatalogError,
)
from backend.app.services.certificate_metadata import (
    CertificateEvidenceConsistencyError,
    CertificateEvidenceUnavailableError,
    CertificateMetadataService,
    CreateCertificateMetadataCommand,
    RegisterInstitutionalForwardingCommand,
    StudentCertificateAuthorizationError,
    UpdateInstitutionalStatusCommand,
)
from backend.app.services.certificate_ocr import (
    OcrDisabledError,
    OcrFormatError,
    OcrLimitError,
    OcrTimeoutError,
    OcrError,
)
from backend.app.services.academic_reports import (
    AcademicReportsRepository,
    ReportAuthorizationError,
)
from backend.app.services.academic_dashboards import (
    AcademicDashboardService,
    DashboardError,
)
from backend.app.services.curricular_context import CurricularContextService
from backend.app.services.curricular_context import (
    StudentDashboardHourBreakdown,
    StudentDashboardHours,
    StudentDashboardSummary,
)
from backend.app.services.notifications import NotificationService
from backend.app.services.privilege_administration import (
    PrivilegeAdministrationService,
    PrivilegeCommand,
    PrivilegeKind,
    PrivilegeOperation,
    PrivilegePermissionError,
    PrivilegeTargetInapplicableError,
    PrivilegeTargetNotFoundError,
    PrivilegeVersionConflictError,
)
from backend.app.services.validator_scope import (
    InvalidValidatorCourseScopeError,
    ValidatorCourseScopeNotFoundError,
    ValidatorCourseScopePermissionError,
    ValidatorCourseScopeService,
)
from backend.app.services.observability import get_correlation_id
from backend.app.services.ov2_03 import (
    ComparisonAuditPersistenceError,
    ComparisonResourceNotFoundError,
    OV203ComparisonService,
)

router = APIRouter(prefix="/academic", tags=["academic"])
T = TypeVar("T")


class AcademicProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: str = Field(min_length=1)
    grade_id: str = Field(min_length=1)
    enrollment: str = Field(min_length=3, max_length=32)
    current_period: int = Field(ge=1, le=20)
    academic_status: AcademicStatus
    admission_year: int = Field(ge=1950, le=2100)


class AcademicProfileResponse(BaseModel):
    profile_id: str
    course_id: str
    course_name: str
    grade_id: str
    grade_name: str
    enrollment: str
    current_period: int
    academic_status: AcademicStatus
    admission_year: int
    created_at: str
    updated_at: str


class CurriculumGradeOptionResponse(BaseModel):
    grade_id: str
    name: str
    active: bool
    state_version: int
    admission_year_start: int | None
    admission_year_end: int | None


class CourseOptionResponse(BaseModel):
    course_id: str
    name: str
    code: str
    active: bool
    grades: list[CurriculumGradeOptionResponse]


class ValidatorCourseAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    can_parameterize_rules: bool | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None


class ValidatorCourseAssignmentResponse(BaseModel):
    assignment_id: str
    validator_user_id: str
    course_id: str
    can_parameterize_rules: bool
    active: bool
    created_at: str
    updated_at: str


class AcademicBindingResponse(BaseModel):
    binding_id: str
    enrollment_raw: str
    status: AcademicBindingStatus
    derivation_status: str
    derivation_rule: str
    derived_data: dict[str, object]
    course_id: str | None
    initial_grade_id: str | None
    current_grade_id: str | None
    confirmed_by: str | None
    confirmed_at: str | None
    rejection_reason: str | None
    state_version: int
    created_at: str
    updated_at: str


class AcademicBindingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enrollment: str = Field(min_length=3, max_length=32)


class AcademicBindingDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: AcademicBindingStatus
    course_id: str | None = Field(default=None, min_length=1)
    initial_grade_id: str | None = Field(default=None, min_length=1)
    current_grade_id: str | None = Field(default=None, min_length=1)
    admission_year: int | None = Field(default=None, ge=1950, le=2100)
    current_period: int | None = Field(default=None, ge=1, le=20)
    academic_status: AcademicStatus | None = None
    reason: str | None = Field(default=None, max_length=2000)


class CurriculumMigrationRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_grade_id: str = Field(min_length=1)
    justification: str = Field(min_length=1, max_length=2000)


class CurriculumMigrationComplementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    complement: str = Field(min_length=1, max_length=2000)


class CurriculumMigrationDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: CurriculumMigrationStatus
    justification: str = Field(min_length=1, max_length=2000)


class CurriculumMigrationResponse(BaseModel):
    request_id: str
    binding_id: str
    course_id: str
    source_grade_id: str
    target_grade_id: str
    state: CurriculumMigrationStatus
    justification: str
    student_complement: str | None
    requested_at: str
    decided_by: str | None
    decided_at: str | None
    decision_justification: str | None
    state_version: int
    created_at: str
    updated_at: str


class CurriculumMigrationDestinationResponse(BaseModel):
    grade_id: str
    name: str


class ValidatorCourseResponse(BaseModel):
    course_id: str
    name: str
    code: str
    active: bool


class CurricularProgressResponse(BaseModel):
    nature: str
    required_hours: int
    computed_hours: int
    missing_hours: int
    mandatory: bool


class CurricularContextResponse(BaseModel):
    status: CurricularProgressStatus
    course_id: str | None
    course_name: str | None
    grade_id: str | None
    grade_name: str | None
    admission_year: int | None
    current_period: int | None
    academic_status: AcademicStatus | None
    requires_ac: bool
    ac_required_hours: int
    ac_computed_hours: int
    ac_missing_hours: int
    progress: list[CurricularProgressResponse]


class StudentDashboardHoursResponse(BaseModel):
    nature: str
    required_hours: int
    declared_hours: int
    approved_hours: int
    awaiting_confirmation_hours: int
    confirmed_hours: int
    refused_hours: int
    missing_hours: int
    recognized_type_count: int
    diversity_satisfied: bool
    requirement_satisfied: bool
    mandatory: bool
    breakdown: list["StudentDashboardHourBreakdownResponse"]


class StudentDashboardHourBreakdownResponse(BaseModel):
    key: str
    label: str
    hours: int
    description: str


class StudentDashboardSummaryResponse(BaseModel):
    status: CurricularProgressStatus
    course_id: str | None
    course_name: str | None
    grade_id: str | None
    grade_name: str | None
    admission_year: int | None
    current_period: int | None
    academic_status: AcademicStatus | None
    requires_ac: bool
    totals: list[StudentDashboardHoursResponse]


class CertificateMetadataRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activity_title: str = Field(min_length=1, max_length=160)
    category_id: str | None = Field(default=None, max_length=80)
    category_nature: Literal["AC"] | None = None
    subtype: str | None = Field(default=None, max_length=80)
    unit_count: int | None = Field(default=None, ge=1, le=1000)
    declared_hours: int = Field(ge=1, le=1000)
    realization_month: int = Field(ge=1, le=12)
    realization_year: int = Field(ge=1950, le=2100)
    reference_semester: str = Field(min_length=6, max_length=6)
    responsible_institution: str = Field(min_length=1, max_length=160)
    proof_type: str = Field(min_length=1, max_length=80)
    project_condition: Literal["COM_PROJETO", "SEM_PROJETO"] | None = None
    project_name: str | None = Field(default=None, max_length=160)
    scholarship_condition: Literal["COM_BOLSA", "SEM_BOLSA"] | None = None


class CertificateMetadataSubtypeOptionResponse(BaseModel):
    subtype_id: str
    name: str


class CertificateMetadataCategoryResponse(BaseModel):
    category_id: str
    name: str
    nature: Literal["AC"]
    requires_subtype: bool
    subtypes: list[str]
    subtype_options: list[CertificateMetadataSubtypeOptionResponse] = Field(
        default_factory=list
    )
    description: str | None
    rule_text: str
    calculation_unit: str
    hours_per_unit: int | None
    semester_limit: int | None
    requires_unit_count: bool
    manual_review: bool


class CertificateMetadataOptionsResponse(BaseModel):
    status: CurricularProgressStatus
    course_id: str | None
    course_name: str | None
    grade_id: str | None
    grade_name: str | None
    categories: list[CertificateMetadataCategoryResponse]


class CertificateMetadataResponse(BaseModel):
    metadata_id: str
    course_id: str
    grade_id: str
    category_id: str
    category_nature: Literal["AC"]
    subtype: str | None
    activity_title: str
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    unit_count: int | None
    potential_hours: int | None
    potential_rule: str
    status: str
    created_at: str
    updated_at: str
    version: int | None
    lifecycle_status: str | None
    project_condition: str | None
    project_name: str | None
    scholarship_condition: str | None


class CertificateFileUploadResponse(BaseModel):
    file_id: str
    metadata_id: str
    original_filename: str
    extension: str
    size_bytes: int
    mime_type: str
    uploaded_at: str
    position: int


class CertificateEvidenceFileResponse(BaseModel):
    file_id: str
    position: int
    original_filename: str
    extension: str
    size_bytes: int
    mime_type: str
    uploaded_at: str


class CertificateEvidenceCollectionResponse(BaseModel):
    metadata_id: str
    version: int
    files: list[CertificateEvidenceFileResponse]


class CertificateOcrSuggestionResponse(BaseModel):
    field: Literal["activity_title", "responsible_institution", "declared_hours", "realization_month", "realization_year"]
    value: str | int | None
    file_id: str
    pages: list[int]
    state: Literal["FOUND", "AMBIGUOUS", "CONFLICT"]


class CertificateOcrResponse(BaseModel):
    metadata_id: str
    file_id: str
    base_version: int
    engine: str
    model: str
    state: Literal["COMPLETE", "PARTIAL", "NO_TEXT"]
    duration_ms: int
    suggestions: list[CertificateOcrSuggestionResponse]


class CertificateSubmissionResponse(BaseModel):
    certificate_id: str
    metadata_id: str
    file_id: str
    course_id: str
    grade_id: str
    docente_status: str
    institutional_status: str
    submitted_at: str
    academic_rule_version_id: str
    academic_rule_checksum: str
    academic_calculation_snapshot: dict[str, object]
    document_date: date | None = None
    deadline_date: date | None = None
    submitted_outside_deadline: bool | None = None
    message: str
    revision_id: str
    revision_number: int
    project_condition: str
    project_name: str | None
    scholarship_condition: str


class CertificateSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_date: date | None = None
    late_justification: str | None = Field(default=None, max_length=1000)


class SubmittedCertificateSummaryResponse(BaseModel):
    certificate_id: str
    category_id: str
    category_nature: Literal["AC"]
    subtype: str | None
    activity_title: str
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    original_filename: str
    docente_status: str
    institutional_status: str
    submitted_at: str
    withdrawn_at: str | None
    revision_id: str | None
    revision_number: int
    project_condition: str | None
    project_name: str | None
    scholarship_condition: str | None
    files: list[CertificateEvidenceFileResponse]


class ValidatorQueueCertificateResponse(BaseModel):
    certificate_id: str
    category_id: str
    student_name: str
    student_enrollment: str
    course_name: str
    course_code: str
    grade_name: str
    category_nature: Literal["AC"]
    subtype: str | None
    activity_title: str
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    docente_status: str
    institutional_status: str
    submitted_at: str
    revision_id: str | None
    revision_number: int


class ValidatorCertificateDecisionHistoryResponse(BaseModel):
    status_type: str
    previous_value: str | None
    new_value: str
    responsible_name: str | None
    reason: str
    changed_at: str
    homologated_hours: int | None
    final_category_id: str | None
    final_subtype: str | None
    revision_id: str | None


class ValidatorInstitutionalForwardingResponse(BaseModel):
    protocol_reference: str | None
    forwarded_at: str
    registered_at: str
    responsible_name: str | None


class ValidatorInstitutionalContextResponse(BaseModel):
    certificate_id: str
    institutional_status: str
    institutional_forwarding: ValidatorInstitutionalForwardingResponse | None
    can_register_forwarding: bool


class ValidatorCertificateDetailResponse(BaseModel):
    certificate_id: str
    student_name: str
    student_enrollment: str
    course_name: str
    course_code: str
    grade_name: str
    category_nature: Literal["AC"]
    subtype: str | None
    proposed_category_id: str
    proposed_subtype: str | None
    final_category_id: str | None
    final_subtype: str | None
    unit_count: int | None
    potential_hours: int | None
    potential_rule: str
    maximum_allowed_hours: int | None
    final_category_options: list[CertificateMetadataCategoryResponse]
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
    file_uploaded_at: str
    file_available: bool
    docente_status: str
    institutional_status: str
    homologated_hours: int
    decision_justification: str | None
    decision_author_name: str | None
    decided_at: str | None
    decision_history: list[ValidatorCertificateDecisionHistoryResponse]
    institutional_forwarding: ValidatorInstitutionalForwardingResponse | None
    submitted_at: str
    revision_id: str | None
    revision_number: int
    project_condition: str | None
    project_name: str | None
    scholarship_condition: str | None
    files: list[CertificateEvidenceFileResponse]
    duplicate_assessment: dict[str, object] | None = None
    duplicate_assessment_history: list[dict[str, object]] = []
    legacy_duplicate_without_assessment: bool = False


class AdministrativeCertificateDetailResponse(BaseModel):
    """Read-only administrative projection of a submitted certificate.

    Administrative reporting may expose academic and workflow metadata, but it
    does not expose validator-only decision affordances, revision identifiers,
    evidence-file identifiers or duplicate-assessment internals.
    """

    certificate_id: str
    student_name: str
    student_enrollment: str
    course_name: str
    course_code: str
    grade_name: str
    category_nature: Literal["AC"]
    subtype: str | None
    proposed_category_id: str
    proposed_subtype: str | None
    final_category_id: str | None
    final_subtype: str | None
    unit_count: int | None
    potential_hours: int | None
    potential_rule: str
    maximum_allowed_hours: int | None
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
    file_uploaded_at: str
    file_available: bool
    docente_status: str
    institutional_status: str
    homologated_hours: int
    decision_justification: str | None
    decision_author_name: str | None
    decided_at: str | None
    decision_history: list[ValidatorCertificateDecisionHistoryResponse]
    institutional_forwarding: ValidatorInstitutionalForwardingResponse | None
    submitted_at: str
    project_condition: str | None
    project_name: str | None
    scholarship_condition: str | None


class CertificateRevisionResponse(BaseModel):
    revision_id: str
    certificate_id: str
    revision_number: int
    author_user_id: str
    submitted_at: str
    file_id: str
    original_filename: str
    activity_title: str
    category_id: str
    category_nature: Literal["AC"]
    subtype: str | None
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    project_condition: str
    project_name: str | None
    scholarship_condition: str
    academic_rule_version_id: str | None
    academic_rule_checksum: str | None
    academic_calculation_snapshot: dict[str, object] | None
    is_current: bool
    files: list[CertificateEvidenceFileResponse]


OV203Signal = Literal["IGUAL", "DIFERENTE", "AUSENTE", "INVALIDO", "CONFLITANTE"]
OV203HashSignal = Literal["HASH_EQUIVALENTE", "HASH_DIFERENTE", "INCONCLUSIVO"]
OV203ComparisonStatus = Literal[
    "HASH_IDENTICO_PRESENTE", "HASH_IDENTICO_AUSENTE", "COMPARACAO_INCONCLUSIVA"
]
OV203ComparisonReason = Literal[
    "SEM_HISTORICO", "COLECAO_INVALIDA", "ARQUIVO_INDISPONIVEL",
    "HASH_INSUFICIENTE", "DADOS_INSUFICIENTES"
]
OV203RecommendationReason = Literal[
    "SEM_REGRA", "HISTORICO_INCOMPLETO", "CONTEXTO_INCOMPATIVEL", "DADOS_INSUFICIENTES"
]
OV203LimitationCode = Literal[
    "SEM_HISTORICO", "COLECAO_INVALIDA", "ARQUIVO_INDISPONIVEL",
    "HASH_INSUFICIENTE", "DADOS_INSUFICIENTES", "SEM_REGRA",
    "HISTORICO_INCOMPLETO", "CONTEXTO_INCOMPATIVEL", "GATE_ACADEMICO_ABERTO"
]
OV203EventType = Literal[
    "REDUNDANCY_CALCULATION_PREPARED", "REDUNDANCY_RECOMMENDATION_PREPARED"
]


class _OV203StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OV203BaseTarget(_OV203StrictModel):
    certificate_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)


class OV203Mechanism(_OV203StrictModel):
    id: Literal["OV2-03-CMP-1"]
    version: Literal["1"]
    hash_algorithm: Literal["SHA-256"]


class OV203Hash(_OV203StrictModel):
    algorithm: str | None = Field(default=None, min_length=1)
    version: str | None = Field(default=None, min_length=1)
    value: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    size_bytes: int | None = Field(default=None, ge=0)
    origin: str | None = Field(default=None, min_length=1)
    reusable: bool
    recalculate_when: str | None = Field(default=None, min_length=1)


class OV203File(_OV203StrictModel):
    file_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\]+$")
    mime_type: str = Field(
        min_length=1,
        pattern=r"^[a-z0-9!#$&^_.+\\-]+/[a-z0-9!#$&^_.+\\-]+$",
    )
    extension: str = Field(min_length=1, pattern=r"^[a-z0-9]+$")
    size_bytes: int = Field(ge=0)
    content_available: bool
    hash: OV203Hash


class OV203PairLimitation(_OV203StrictModel):
    code: Literal["ARQUIVO_INDISPONIVEL", "HASH_INSUFICIENTE", "COLECAO_INVALIDA", "DADOS_INSUFICIENTES"]
    message: str = Field(min_length=1, max_length=500)


class OV203MetadataSignals(_OV203StrictModel):
    title: OV203Signal
    responsible_institution: OV203Signal
    realization_month_year: OV203Signal
    declared_hours: OV203Signal
    reference_semester: OV203Signal
    category: OV203Signal
    subtype: OV203Signal
    proof_type: OV203Signal
    project_name: OV203Signal
    project_condition: OV203Signal
    scholarship_condition: OV203Signal


class OV203Pair(_OV203StrictModel):
    base_file: OV203File
    target_file: OV203File
    hash_signal: OV203HashSignal
    metadata_signals: OV203MetadataSignals
    text_signal: OV203Signal
    limitations: list[OV203PairLimitation] = Field(max_length=4)

    @model_validator(mode="after")
    def validate_hash_signal(self):
        if self.hash_signal == "INCONCLUSIVO":
            return self
        if self.base_file.hash.value is None or self.target_file.hash.value is None:
            raise ValueError("hash conclusivo exige valor nos dois arquivos")
        return self


class OV203SignalCounts(_OV203StrictModel):
    IGUAL: int = Field(ge=0)
    DIFERENTE: int = Field(ge=0)
    AUSENTE: int = Field(ge=0)
    INVALIDO: int = Field(ge=0)
    CONFLITANTE: int = Field(ge=0)


class OV203MetadataCounts(_OV203StrictModel):
    title: OV203SignalCounts
    responsible_institution: OV203SignalCounts
    realization_month_year: OV203SignalCounts
    declared_hours: OV203SignalCounts
    reference_semester: OV203SignalCounts
    category: OV203SignalCounts
    subtype: OV203SignalCounts
    proof_type: OV203SignalCounts
    project_name: OV203SignalCounts
    project_condition: OV203SignalCounts
    scholarship_condition: OV203SignalCounts


class OV203Counts(_OV203StrictModel):
    pair_count: int = Field(ge=0, le=25)
    hash_equivalent_count: int = Field(ge=0, le=25)
    hash_different_count: int = Field(ge=0, le=25)
    hash_inconclusive_count: int = Field(ge=0, le=25)
    metadata_by_status: OV203MetadataCounts
    text_by_status: OV203SignalCounts

    @model_validator(mode="after")
    def validate_counts(self):
        if self.hash_equivalent_count + self.hash_different_count + self.hash_inconclusive_count != self.pair_count:
            raise ValueError("contagens de hash nao reconciliam pair_count")
        for counts in self.metadata_by_status.model_dump().values():
            if sum(counts.values()) != self.pair_count:
                raise ValueError("contagens de metadados nao reconciliam pair_count")
        if sum(self.text_by_status.model_dump().values()) != self.pair_count:
            raise ValueError("contagens de texto nao reconciliam pair_count")
        return self


class OV203ComparisonEvidence(_OV203StrictModel):
    status: OV203ComparisonStatus
    reason_code: OV203ComparisonReason | None
    mechanism: OV203Mechanism
    pairs: list[OV203Pair] = Field(max_length=25)
    counts: OV203Counts

    @model_validator(mode="after")
    def validate_comparison(self):
        if self.counts.pair_count != len(self.pairs):
            raise ValueError("pair_count nao corresponde aos pares")

        expected_hash_counts = {
            "HASH_EQUIVALENTE": 0,
            "HASH_DIFERENTE": 0,
            "INCONCLUSIVO": 0,
        }
        expected_metadata_counts = {
            field: {
                "IGUAL": 0,
                "DIFERENTE": 0,
                "AUSENTE": 0,
                "INVALIDO": 0,
                "CONFLITANTE": 0,
            }
            for field in (
                "title",
                "responsible_institution",
                "realization_month_year",
                "declared_hours",
                "reference_semester",
                "category",
                "subtype",
                "proof_type",
                "project_name",
                "project_condition",
                "scholarship_condition",
            )
        }
        expected_text_counts = {
            "IGUAL": 0,
            "DIFERENTE": 0,
            "AUSENTE": 0,
            "INVALIDO": 0,
            "CONFLITANTE": 0,
        }
        for pair in self.pairs:
            expected_hash_counts[pair.hash_signal] += 1
            for field, signal in pair.metadata_signals.model_dump().items():
                expected_metadata_counts[field][signal] += 1
            expected_text_counts[pair.text_signal] += 1

        if self.counts.hash_equivalent_count != expected_hash_counts["HASH_EQUIVALENTE"]:
            raise ValueError("contagem de hashes equivalentes nao corresponde aos pares")
        if self.counts.hash_different_count != expected_hash_counts["HASH_DIFERENTE"]:
            raise ValueError("contagem de hashes diferentes nao corresponde aos pares")
        if self.counts.hash_inconclusive_count != expected_hash_counts["INCONCLUSIVO"]:
            raise ValueError("contagem de hashes inconclusivos nao corresponde aos pares")
        if self.counts.metadata_by_status.model_dump() != expected_metadata_counts:
            raise ValueError("mapas de metadados nao correspondem aos pares")
        if self.counts.text_by_status.model_dump() != expected_text_counts:
            raise ValueError("mapa de texto nao corresponde aos pares")

        has_inconclusive_pair = expected_hash_counts["INCONCLUSIVO"] > 0
        if self.status in {"HASH_IDENTICO_PRESENTE", "HASH_IDENTICO_AUSENTE"}:
            if self.reason_code is not None or not self.pairs:
                raise ValueError("comparacao conclusiva exige motivo nulo e pares")
            if has_inconclusive_pair:
                raise ValueError("par inconclusivo impede comparacao conclusiva")
            if self.status == "HASH_IDENTICO_PRESENTE" and expected_hash_counts["HASH_EQUIVALENTE"] == 0:
                raise ValueError("HASH_IDENTICO_PRESENTE exige hash equivalente")
            if self.status == "HASH_IDENTICO_AUSENTE" and expected_hash_counts["HASH_EQUIVALENTE"] > 0:
                raise ValueError("HASH_IDENTICO_AUSENTE nao aceita hash equivalente")
        else:
            if self.reason_code is None:
                raise ValueError("comparacao inconclusiva exige motivo")
            if self.pairs and not has_inconclusive_pair:
                raise ValueError("comparacao inconclusiva exige par inconclusivo")
            if not self.pairs and self.reason_code != "COLECAO_INVALIDA":
                raise ValueError("comparacao sem pares exige colecao invalida")
        return self


class OV203Hours(_OV203StrictModel):
    declared_hours: int = Field(ge=0)
    previously_credited_hours: int = Field(ge=0)
    still_applicable_hours: int = Field(ge=0)
    credited_this_evaluation: int = Field(ge=0)
    redundant_hours: int = Field(ge=0)
    not_applied_hours: int = Field(ge=0)
    remaining_limit: int = Field(ge=0)


class OV203Rule(_OV203StrictModel):
    rule_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    checksum: str = Field(min_length=1)
    origin: Literal["INSTITUTIONAL", "SYNTHETIC"]
    snapshot_id: str = Field(min_length=1)


class OV203ReductionCause(_OV203StrictModel):
    code: str = Field(min_length=1)
    hours: int = Field(ge=0)
    primary: bool


class OV203Recommendation(_OV203StrictModel):
    status: Literal["TOTAL", "PARCIAL", "INEXISTENTE", "INCONCLUSIVO"]
    reason_code: OV203RecommendationReason | None
    hours: OV203Hours | None
    rule: OV203Rule | None
    history_items_considered: list[str]
    reduction_causes: list[OV203ReductionCause]
    explanation: str = Field(max_length=2000)
    institutional_conclusion: Literal[False]
    human_decision_pending: Literal[True]

    @model_validator(mode="after")
    def validate_recommendation(self):
        if any(not item.strip() for item in self.history_items_considered) or len(set(self.history_items_considered)) != len(self.history_items_considered):
            raise ValueError("historico considerado deve conter ocorrencias unicas e nao vazias")
        if self.status == "INCONCLUSIVO":
            if self.reason_code is None or self.hours is not None or self.rule is not None:
                raise ValueError("recomendacao inconclusiva exige motivo e horas/regra nulas")
        elif self.reason_code is not None or self.hours is None or self.rule is None:
            raise ValueError("recomendacao conclusiva exige horas/regra e motivo nulo")
        return self


class OV203AuditEvent(_OV203StrictModel):
    event_type: OV203EventType
    event_id: str = Field(min_length=1)
    occurred_at: str = Field(
        min_length=20,
        pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$",
    )


class OV203TechnicalAudit(_OV203StrictModel):
    event_types: list[OV203EventType] = Field(min_length=2, max_length=2)
    events: list[OV203AuditEvent] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def validate_events(self):
        expected = ["REDUNDANCY_CALCULATION_PREPARED", "REDUNDANCY_RECOMMENDATION_PREPARED"]
        if self.event_types != expected or [event.event_type for event in self.events] != expected:
            raise ValueError("auditoria tecnica deve conter exatamente os dois eventos na ordem contratual")
        return self


class OV203Limitation(_OV203StrictModel):
    code: OV203LimitationCode
    message: str = Field(min_length=1, max_length=500)


class OV203ComparisonResponse(_OV203StrictModel):
    correlation_id: str = Field(min_length=1)
    evidence_snapshot_id: str | None = Field(default=None, min_length=1)
    evidence_snapshot_digest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    base: OV203BaseTarget
    target: OV203BaseTarget
    comparison_evidence: OV203ComparisonEvidence
    redundancy_recommendation: OV203Recommendation
    limitations: list[OV203Limitation]
    technical_audit: OV203TechnicalAudit


class AcademicTimelineEntryResponse(BaseModel):
    event_id: str
    certificate_id: str
    revision_id: str
    axis: Literal["DOCENTE", "INSTITUCIONAL"]
    previous_state: str | None
    new_state: str
    author_user_id: str
    author_name: str | None
    reason: str | None
    occurred_at: str


class ValidatorCertificateDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(min_length=1, max_length=32)
    homologated_hours: int | None = Field(default=None, ge=0, le=1000)
    justification: str | None = None
    final_category_id: str | None = Field(default=None, max_length=80)
    final_subtype: str | None = Field(default=None, max_length=80)


class ValidatorInstitutionalForwardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol_reference: str | None = Field(default=None, max_length=120)
    forwarded_at: str | None = Field(default=None, max_length=10)


class ValidatorInstitutionalStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(min_length=1, max_length=40)


class NotificationEventResponse(BaseModel):
    notification_id: str
    event_type: NotificationEventType
    title: str
    message: str
    related_entity_type: str | None
    related_entity_id: str | None
    created_at: str
    recipient_user_id: str
    channel: Literal["INTERNAL"]
    event_reason: str | None
    academic_state: str | None
    operational_state: str | None
    revision_id: str | None
    course_id: str | None


class AdminCourseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    code: str = Field(min_length=1, max_length=40)


class AdminGradeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    admission_year_start: int | None = Field(default=None, ge=1950, le=2200)
    admission_year_end: int | None = Field(default=None, ge=1950, le=2200)


class AdminGradeSuccessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_grade_id: str = Field(min_length=1, max_length=120)
    effective_from: date
    effective_to: date | None = None
    source_reference: str = Field(min_length=1, max_length=240)


class GradeSuccessionTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_state_version: int = Field(ge=1)


class GradeSuccessionUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_grade_id: str = Field(min_length=1, max_length=120)
    effective_from: date
    effective_to: date | None = None
    source_reference: str = Field(min_length=1, max_length=240)
    expected_state_version: int = Field(ge=1)


class AdminCategoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=500)
    requires_manual_review: bool = False
    nature: CurricularRequirementNature = CurricularRequirementNature.AC


class AdminSubcategoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=500)


class AdminRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: str = Field(min_length=1, max_length=80)
    subcategory_id: str | None = Field(default=None, max_length=80)
    limit_type: CurricularRuleLimitType
    limit_value: int = Field(ge=0)
    limit_unit: CurricularRuleLimitUnit
    admission_year_start: int | None = Field(default=None, ge=1950, le=2200)
    admission_year_end: int | None = Field(default=None, ge=1950, le=2200)
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    requires_formal_proof: bool = True
    requires_manual_review: bool = False
    allows_unlisted: bool = False


class AdminRequirementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nature: CurricularRequirementNature = CurricularRequirementNature.AC
    required_hours: int = Field(ge=1, le=10000)
    mandatory: bool = True


class AdminCourseResponse(BaseModel):
    course_id: str
    name: str
    code: str
    active: bool
    administrative_status: AcademicCatalogState
    version: int
    created_by: str | None
    updated_by: str | None
    created_at: str | None
    updated_at: str | None


class AdminGradeResponse(BaseModel):
    grade_id: str
    course_id: str
    name: str
    active: bool
    admission_year_start: int | None
    admission_year_end: int | None
    administrative_status: AcademicCatalogState
    version: int
    state_version: int
    created_by: str | None
    updated_by: str | None
    created_at: str | None
    updated_at: str | None


class AdminGradeSuccessionResponse(BaseModel):
    succession_id: str
    course_id: str
    source_grade_id: str
    source_grade_name: str
    target_grade_id: str
    target_grade_name: str
    effective_from: str
    effective_to: str | None
    source_reference: str
    active: bool
    created_at: str
    state: GradeSuccessionState
    state_version: int
    approved_by: str | None = None
    approved_at: str | None = None
    can_activate: bool = False


class AdminGradeSuccessionOptionResponse(BaseModel):
    grade_id: str
    name: str
    active: bool
    administrative_status: AcademicCatalogState
    admission_year_start: int | None
    admission_year_end: int | None


class GradeSuccessionEventResponse(BaseModel):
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
    occurred_at: str


class AdminSubcategoryResponse(BaseModel):
    subcategory_id: str
    course_id: str
    grade_id: str | None
    category_id: str
    name: str
    description: str | None
    active: bool
    administrative_status: AcademicCatalogState
    version: int


class AdminCategoryResponse(BaseModel):
    category_id: str
    course_id: str
    grade_id: str | None
    name: str
    nature: CurricularRequirementNature
    description: str | None
    active: bool
    requires_manual_review: bool
    administrative_status: AcademicCatalogState
    version: int
    subcategories: list[AdminSubcategoryResponse]


class AdminRuleResponse(BaseModel):
    rule_id: str
    course_id: str
    grade_id: str
    category_id: str
    subcategory_id: str | None
    nature: CurricularRequirementNature
    limit_type: CurricularRuleLimitType
    limit_value: int
    limit_unit: CurricularRuleLimitUnit
    admission_year_start: int | None
    admission_year_end: int | None
    effective_from: str | None
    effective_to: str | None
    requires_formal_proof: bool
    requires_manual_review: bool
    allows_unlisted: bool
    active: bool
    administrative_status: AcademicCatalogState
    version: int


class AdminRequirementResponse(BaseModel):
    requirement_id: str
    grade_id: str
    nature: CurricularRequirementNature
    required_hours: int
    mandatory: bool
    active: bool


class AdminCatalogHistoryResponse(BaseModel):
    history_id: str
    entity_type: str
    entity_id: str
    course_id: str | None
    grade_id: str | None
    action: str
    version: int
    actor_user_id: str
    occurred_at: str
    before_state: dict[str, object] | None
    after_state: dict[str, object] | None


class PublishAcademicRuleVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effective_from: datetime
    effective_to: datetime | None = None


class AcademicRuleVersionResponse(BaseModel):
    rule_version_id: str
    course_id: str
    grade_id: str
    version_number: int
    checksum: str
    canonical_content: dict[str, object]
    effective_from: str
    effective_to: str | None
    status: AcademicRuleVersionStatus
    state_version: int
    approved_by: str | None
    approved_at: str | None
    activated_by: str | None
    activated_at: str | None
    superseded_at: str | None


class ConfigureSubmissionDeadlineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    months: int = Field(default=6, ge=1, le=120)
    effective_from: datetime | None = None


class SubmissionDeadlinePolicyResponse(BaseModel):
    policy_id: str
    course_id: str
    months: int
    version_number: int
    effective_from: str
    configured_by: str
    configured_at: str


class ReviewAcademicRuleVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool
    note: str | None = Field(default=None, max_length=1000)


class CopyCourseConfigurationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    destination_course_name: str = Field(min_length=1, max_length=200)
    destination_course_code: str = Field(min_length=1, max_length=40)


class AcademicActivityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=5000)
    required_hours: int = Field(default=0, ge=0, le=10000)


class AcademicActivityRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_kind: str = Field(min_length=1, max_length=80)
    rule_content: dict[str, object]


class AcademicActivityItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=5000)
    taxonomy_id: str | None = Field(default=None, max_length=160)
    rules: list[AcademicActivityRuleRequest] = Field(default_factory=list)


class AcademicActivityGlobalRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_kind: str = Field(min_length=1, max_length=80)
    rule_content: dict[str, object]


class AcademicActivityVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effective_from: datetime
    effective_to: datetime | None = None
    items: list[AcademicActivityItemRequest] = Field(default_factory=list)
    global_rules: list[AcademicActivityGlobalRuleRequest] = Field(default_factory=list)


class AcademicActivityResponse(BaseModel):
    activity_id: str
    course_id: str
    grade_id: str
    name: str
    description: str | None
    required_hours: int
    state: AcademicCatalogState
    version: int
    created_by: str
    created_at: str
    approved_by: str | None
    approved_at: str | None


class AcademicActivityVersionResponse(BaseModel):
    activity_version_id: str
    activity_id: str
    version_number: int
    status: AcademicActivityVersionStatus
    checksum: str
    canonical_content: dict[str, object]
    effective_from: str
    effective_to: str | None
    authored_by: str
    authored_at: str
    state_version: int


class AcademicActivityRuleResponse(BaseModel):
    activity_rule_id: str
    item_id: str
    rule_kind: str
    rule_content: dict[str, object]


class AcademicActivityItemResponse(BaseModel):
    item_id: str
    activity_version_id: str
    taxonomy_id: str | None
    name: str
    description: str | None
    rules: list[AcademicActivityRuleResponse]


class AcademicActivityGlobalRuleResponse(BaseModel):
    global_rule_id: str
    activity_version_id: str
    rule_kind: str
    rule_content: dict[str, object]


class AcademicActivityCatalogResponse(BaseModel):
    activity: AcademicActivityResponse
    version: AcademicActivityVersionResponse | None
    items: list[AcademicActivityItemResponse]
    global_rules: list[AcademicActivityGlobalRuleResponse]


class AcademicRuleParameterResponse(BaseModel):
    key: str
    label: str
    description: str
    parameter_type: Literal["number", "integer", "boolean", "string"]
    required: bool
    minimum: float | None = None
    maximum: float | None = None


class AcademicRuleTypeResponse(BaseModel):
    code: str
    name: str
    description: str
    parameters: list[AcademicRuleParameterResponse]
    allows_multiple: bool


class AcademicActivityTaxonomyResponse(BaseModel):
    taxonomy_id: str
    parent_taxonomy_id: str | None
    name: str
    active: bool


def get_academic_profile_service(request: Request) -> AcademicProfileService:
    return request.app.state.academic_profile_service


def get_academic_binding_service(request: Request) -> AcademicBindingService:
    return request.app.state.academic_binding_service


def get_curricular_context_service(request: Request) -> CurricularContextService:
    return request.app.state.curricular_context_service


def get_academic_dashboard_service(request: Request) -> AcademicDashboardService:
    return request.app.state.academic_dashboard_service


def get_certificate_metadata_service(request: Request) -> CertificateMetadataService:
    return request.app.state.certificate_metadata_service


def get_notification_service(request: Request) -> NotificationService:
    return request.app.state.notification_service


def get_validator_course_scope_service(
    request: Request,
) -> ValidatorCourseScopeService:
    return request.app.state.validator_course_scope_service


def get_privilege_administration_service(
    request: Request,
) -> PrivilegeAdministrationService:
    return request.app.state.privilege_administration_service


def get_academic_catalog_service(request: Request) -> AcademicCatalogService:
    return request.app.state.academic_catalog_service


def get_academic_rule_version_service(request: Request) -> AcademicRuleVersionService:
    return request.app.state.academic_rule_version_service


def get_academic_activity_catalog_service(
    request: Request,
) -> AcademicActivityCatalogService:
    return request.app.state.academic_activity_catalog_service


def get_ov2_03_comparison_service(request: Request) -> OV203ComparisonService:
    return request.app.state.ov2_03_comparison_service


@router.get("/admin/courses", response_model=list[AdminCourseResponse])
def list_admin_courses(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminCourseResponse]:
    courses = _catalog_call(lambda: service.list_courses(current_account))
    return [_admin_course_response(course) for course in courses]


@router.post("/admin/courses", response_model=AdminCourseResponse, status_code=201)
def create_admin_course(
    payload: AdminCourseRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCourseResponse:
    course = _catalog_call(
        lambda: service.create_course(current_account, CourseCommand(**payload.model_dump()))
    )
    response.headers["ETag"] = _etag(course.version)
    return _admin_course_response(course)


@router.get("/admin/courses/{course_id}", response_model=AdminCourseResponse)
def read_admin_course(
    course_id: str,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCourseResponse:
    courses = _catalog_call(lambda: service.list_courses(current_account))
    course = next((item for item in courses if item.course_id == course_id), None)
    if course is None:
        raise HTTPException(status_code=404, detail="Curso não encontrado.")
    response.headers["ETag"] = _etag(course.version)
    return _admin_course_response(course)


@router.put("/admin/courses/{course_id}", response_model=AdminCourseResponse)
def update_admin_course(
    course_id: str,
    payload: AdminCourseRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCourseResponse:
    course = _catalog_call(
        lambda: service.update_course(
            current_account,
            course_id=course_id,
            expected_version=_required_admin_version(if_match),
            command=CourseCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(course.version)
    return _admin_course_response(course)


@router.delete("/admin/courses/{course_id}", response_model=AdminCourseResponse)
def inactivate_admin_course(
    course_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCourseResponse:
    course = _catalog_call(
        lambda: service.update_course(
            current_account,
            course_id=course_id,
            expected_version=_required_admin_version(if_match),
            inactivate=True,
        )
    )
    response.headers["ETag"] = _etag(course.version)
    return _admin_course_response(course)


@router.post("/admin/courses/{course_id}/activate", response_model=AdminCourseResponse)
def activate_admin_course(
    course_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCourseResponse:
    course = _catalog_call(
        lambda: service.activate_course(
            current_account,
            course_id=course_id,
            expected_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(course.version)
    return _admin_course_response(course)


@router.get(
    "/admin/courses/{course_id}/grades",
    response_model=list[AdminGradeResponse],
)
def list_admin_grades(
    course_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminGradeResponse]:
    grades = _catalog_call(
        lambda: service.list_grades(current_account, course_id=course_id)
    )
    return [_admin_grade_response(grade) for grade in grades]


@router.get(
    "/admin/courses/{course_id}/grades/{grade_id}/successions",
    response_model=list[AdminGradeSuccessionResponse],
)
def list_admin_grade_successions(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminGradeSuccessionResponse]:
    successions = _catalog_call(
        lambda: service.list_grade_successions(
            current_account, course_id=course_id, source_grade_id=grade_id
        )
    )
    return [_admin_grade_succession_response(item) for item in successions]


@router.get(
    "/admin/courses/{course_id}/grades/{grade_id}/succession-options",
    response_model=list[AdminGradeSuccessionOptionResponse],
)
def list_admin_grade_succession_options(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminGradeSuccessionOptionResponse]:
    grades = _catalog_call(
        lambda: service.list_grade_succession_options(
            current_account, course_id=course_id, source_grade_id=grade_id
        )
    )
    return [
        AdminGradeSuccessionOptionResponse(
            grade_id=grade.grade_id,
            name=grade.name,
            active=grade.active,
            administrative_status=grade.administrative_status,
            admission_year_start=grade.admission_year_start,
            admission_year_end=grade.admission_year_end,
        )
        for grade in grades
    ]


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/successions",
    response_model=AdminGradeSuccessionResponse,
    status_code=201,
)
def create_admin_grade_succession(
    course_id: str,
    grade_id: str,
    payload: AdminGradeSuccessionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.create_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            command=GradeSuccessionCommand(**payload.model_dump()),
        )
    )
    return _admin_grade_succession_response(succession)


@router.put(
    "/admin/courses/{course_id}/grades/{grade_id}/successions/{succession_id}",
    response_model=AdminGradeSuccessionResponse,
)
def update_admin_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionUpdateRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.update_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            command=GradeSuccessionCommand(**payload.model_dump(exclude={"expected_state_version"})),
            expected_state_version=payload.expected_state_version,
        )
    )
    return _admin_grade_succession_response(succession)


@router.get(
    "/admin/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/history",
    response_model=list[GradeSuccessionEventResponse],
)
def list_admin_grade_succession_history(
    course_id: str,
    grade_id: str,
    succession_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[GradeSuccessionEventResponse]:
    events = _catalog_call(
        lambda: service.list_grade_succession_events(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
        )
    )
    return [_grade_succession_event_response(event) for event in events]


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/submit",
    response_model=AdminGradeSuccessionResponse,
)
def submit_admin_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.submit_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _admin_grade_succession_response(succession)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/approve",
    response_model=AdminGradeSuccessionResponse,
)
def approve_admin_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.approve_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _admin_grade_succession_response(succession)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/inactivate",
    response_model=AdminGradeSuccessionResponse,
)
def inactivate_admin_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.inactivate_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _admin_grade_succession_response(succession)


@router.get(
    "/validators/courses/{course_id}/grades",
    response_model=list[AdminGradeResponse],
)
def list_validator_grades(
    course_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminGradeResponse]:
    grades = _catalog_call(
        lambda: service.list_validator_grades(current_account, course_id=course_id)
    )
    return [_admin_grade_response(grade) for grade in grades]


@router.get(
    "/validators/courses/{course_id}/grades/{grade_id}/successions",
    response_model=list[AdminGradeSuccessionResponse],
)
def list_validator_grade_successions(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminGradeSuccessionResponse]:
    successions = _catalog_call(
        lambda: service.list_grade_successions(
            current_account, course_id=course_id, source_grade_id=grade_id
        )
    )
    return [
        _validator_grade_succession_response(item, current_account, service)
        for item in successions
    ]


@router.get(
    "/validators/courses/{course_id}/grades/{grade_id}/succession-options",
    response_model=list[AdminGradeSuccessionOptionResponse],
)
def list_validator_grade_succession_options(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminGradeSuccessionOptionResponse]:
    grades = _catalog_call(
        lambda: service.list_grade_succession_options(
            current_account, course_id=course_id, source_grade_id=grade_id
        )
    )
    return [
        AdminGradeSuccessionOptionResponse(
            grade_id=grade.grade_id,
            name=grade.name,
            active=grade.active,
            administrative_status=grade.administrative_status,
            admission_year_start=grade.admission_year_start,
            admission_year_end=grade.admission_year_end,
        )
        for grade in grades
    ]


@router.post(
    "/validators/courses/{course_id}/grades/{grade_id}/successions",
    response_model=AdminGradeSuccessionResponse,
    status_code=201,
)
def create_validator_grade_succession(
    course_id: str,
    grade_id: str,
    payload: AdminGradeSuccessionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.create_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            command=GradeSuccessionCommand(**payload.model_dump()),
        )
    )
    return _validator_grade_succession_response(succession, current_account, service)


@router.put(
    "/validators/courses/{course_id}/grades/{grade_id}/successions/{succession_id}",
    response_model=AdminGradeSuccessionResponse,
)
def update_validator_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionUpdateRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.update_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            command=GradeSuccessionCommand(**payload.model_dump(exclude={"expected_state_version"})),
            expected_state_version=payload.expected_state_version,
        )
    )
    return _validator_grade_succession_response(succession, current_account, service)


@router.get(
    "/validators/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/history",
    response_model=list[GradeSuccessionEventResponse],
)
def list_validator_grade_succession_history(
    course_id: str,
    grade_id: str,
    succession_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[GradeSuccessionEventResponse]:
    events = _catalog_call(
        lambda: service.list_grade_succession_events(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
        )
    )
    return [_grade_succession_event_response(event) for event in events]


@router.post(
    "/validators/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/submit",
    response_model=AdminGradeSuccessionResponse,
)
def submit_validator_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.submit_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _validator_grade_succession_response(succession, current_account, service)


@router.post(
    "/validators/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/approve",
    response_model=AdminGradeSuccessionResponse,
)
def approve_validator_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.approve_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _validator_grade_succession_response(succession, current_account, service)


@router.post(
    "/validators/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/activate",
    response_model=AdminGradeSuccessionResponse,
)
def activate_validator_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.activate_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _validator_grade_succession_response(succession, current_account, service)


@router.post(
    "/validators/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/remove",
    response_model=AdminGradeSuccessionResponse,
)
def remove_validator_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.remove_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _validator_grade_succession_response(succession, current_account, service)


@router.post(
    "/validators/courses/{course_id}/grades/{grade_id}/successions/{succession_id}/inactivate",
    response_model=AdminGradeSuccessionResponse,
)
def inactivate_validator_grade_succession(
    course_id: str,
    grade_id: str,
    succession_id: str,
    payload: GradeSuccessionTransitionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeSuccessionResponse:
    succession = _catalog_call(
        lambda: service.inactivate_grade_succession(
            current_account,
            course_id=course_id,
            source_grade_id=grade_id,
            succession_id=succession_id,
            expected_state_version=payload.expected_state_version,
        )
    )
    return _validator_grade_succession_response(succession, current_account, service)


@router.post(
    "/admin/courses/{course_id}/grades",
    response_model=AdminGradeResponse,
    status_code=201,
)
def create_admin_grade(
    course_id: str,
    payload: AdminGradeRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeResponse:
    grade = _catalog_call(
        lambda: service.create_grade(
            current_account, course_id=course_id, command=GradeCommand(**payload.model_dump())
        )
    )
    response.headers["ETag"] = _etag(grade.version)
    return _admin_grade_response(grade)


@router.put(
    "/admin/courses/{course_id}/grades/{grade_id}",
    response_model=AdminGradeResponse,
)
def update_admin_grade(
    course_id: str,
    grade_id: str,
    payload: AdminGradeRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeResponse:
    grade = _catalog_call(
        lambda: service.update_grade(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            expected_version=_required_admin_version(if_match),
            command=GradeCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(grade.version)
    return _admin_grade_response(grade)


@router.delete(
    "/admin/courses/{course_id}/grades/{grade_id}",
    response_model=AdminGradeResponse,
)
def inactivate_admin_grade(
    course_id: str,
    grade_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminGradeResponse:
    grade = _catalog_call(
        lambda: service.update_grade(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            expected_version=_required_admin_version(if_match),
            inactivate=True,
        )
    )
    response.headers["ETag"] = _etag(grade.version)
    return _admin_grade_response(grade)


@router.get(
    "/admin/courses/{course_id}/grades/{grade_id}/categories",
    response_model=list[AdminCategoryResponse],
)
def list_admin_categories(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminCategoryResponse]:
    categories = _catalog_call(
        lambda: service.list_categories(
            current_account, course_id=course_id, grade_id=grade_id
        )
    )
    return [_admin_category_response(category) for category in categories]


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/categories",
    response_model=AdminCategoryResponse,
    status_code=201,
)
def create_admin_category(
    course_id: str,
    grade_id: str,
    payload: AdminCategoryRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCategoryResponse:
    category = _catalog_call(
        lambda: service.create_category(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            command=CategoryCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(category.version)
    return _admin_category_response(category)


@router.put(
    "/admin/courses/{course_id}/grades/{grade_id}/categories/{category_id}",
    response_model=AdminCategoryResponse,
)
def update_admin_category(
    course_id: str,
    grade_id: str,
    category_id: str,
    payload: AdminCategoryRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCategoryResponse:
    category = _catalog_call(
        lambda: service.update_category(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            expected_version=_required_admin_version(if_match),
            command=CategoryCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(category.version)
    return _admin_category_response(category)


@router.delete(
    "/admin/courses/{course_id}/grades/{grade_id}/categories/{category_id}",
    response_model=AdminCategoryResponse,
)
def inactivate_admin_category(
    course_id: str,
    grade_id: str,
    category_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCategoryResponse:
    category = _catalog_call(
        lambda: service.update_category(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            expected_version=_required_admin_version(if_match),
            inactivate=True,
        )
    )
    response.headers["ETag"] = _etag(category.version)
    return _admin_category_response(category)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/categories/{category_id}/activate",
    response_model=AdminCategoryResponse,
)
def activate_admin_category(
    course_id: str,
    grade_id: str,
    category_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminCategoryResponse:
    category = _catalog_call(
        lambda: service.activate_category(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            expected_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(category.version)
    return _admin_category_response(category)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/categories/{category_id}/subcategories",
    response_model=AdminSubcategoryResponse,
    status_code=201,
)
def create_admin_subcategory(
    course_id: str,
    grade_id: str,
    category_id: str,
    payload: AdminSubcategoryRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminSubcategoryResponse:
    subcategory = _catalog_call(
        lambda: service.create_subcategory(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            command=SubcategoryCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(subcategory.version)
    return _admin_subcategory_response(subcategory)


@router.put(
    "/admin/courses/{course_id}/grades/{grade_id}/categories/{category_id}/subcategories/{subcategory_id}",
    response_model=AdminSubcategoryResponse,
)
def update_admin_subcategory(
    course_id: str,
    grade_id: str,
    category_id: str,
    subcategory_id: str,
    payload: AdminSubcategoryRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminSubcategoryResponse:
    subcategory = _catalog_call(
        lambda: service.update_subcategory(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            subcategory_id=subcategory_id,
            expected_version=_required_admin_version(if_match),
            command=SubcategoryCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(subcategory.version)
    return _admin_subcategory_response(subcategory)


@router.delete(
    "/admin/courses/{course_id}/grades/{grade_id}/categories/{category_id}/subcategories/{subcategory_id}",
    response_model=AdminSubcategoryResponse,
)
def inactivate_admin_subcategory(
    course_id: str,
    grade_id: str,
    category_id: str,
    subcategory_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminSubcategoryResponse:
    subcategory = _catalog_call(
        lambda: service.update_subcategory(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            subcategory_id=subcategory_id,
            expected_version=_required_admin_version(if_match),
            inactivate=True,
        )
    )
    response.headers["ETag"] = _etag(subcategory.version)
    return _admin_subcategory_response(subcategory)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/categories/{category_id}/subcategories/{subcategory_id}/activate",
    response_model=AdminSubcategoryResponse,
)
def activate_admin_subcategory(
    course_id: str,
    grade_id: str,
    category_id: str,
    subcategory_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminSubcategoryResponse:
    subcategory = _catalog_call(
        lambda: service.activate_subcategory(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            subcategory_id=subcategory_id,
            expected_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(subcategory.version)
    return _admin_subcategory_response(subcategory)


@router.get(
    "/admin/courses/{course_id}/grades/{grade_id}/rules",
    response_model=list[AdminRuleResponse],
)
def list_admin_rules(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminRuleResponse]:
    rules = _catalog_call(
        lambda: service.list_rules(
            current_account, course_id=course_id, grade_id=grade_id
        )
    )
    return [_admin_rule_response(rule) for rule in rules]


@router.get(
    "/admin/courses/{course_id}/grades/{grade_id}/requirements",
    response_model=list[AdminRequirementResponse],
)
def list_admin_requirements(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminRequirementResponse]:
    requirements = _catalog_call(
        lambda: service.list_requirements(
            current_account, course_id=course_id, grade_id=grade_id
        )
    )
    return [_admin_requirement_response(item) for item in requirements]


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/requirements",
    response_model=AdminRequirementResponse,
    status_code=201,
)
def create_admin_requirement(
    course_id: str,
    grade_id: str,
    payload: AdminRequirementRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminRequirementResponse:
    requirement = _catalog_call(
        lambda: service.create_requirement(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            command=RequirementCommand(**payload.model_dump()),
        )
    )
    return _admin_requirement_response(requirement)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/requirements/{requirement_id}/activate",
    response_model=AdminRequirementResponse,
)
def activate_admin_requirement(
    course_id: str,
    grade_id: str,
    requirement_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminRequirementResponse:
    requirement = _catalog_call(
        lambda: service.activate_requirement(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            requirement_id=requirement_id,
        )
    )
    return _admin_requirement_response(requirement)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/requirements/{requirement_id}/inactivate",
    response_model=AdminRequirementResponse,
)
def inactivate_admin_requirement(
    course_id: str,
    grade_id: str,
    requirement_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminRequirementResponse:
    requirement = _catalog_call(
        lambda: service.inactivate_requirement(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            requirement_id=requirement_id,
        )
    )
    return _admin_requirement_response(requirement)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/rules",
    response_model=AdminRuleResponse,
    status_code=201,
)
def create_admin_rule(
    course_id: str,
    grade_id: str,
    payload: AdminRuleRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminRuleResponse:
    rule = _catalog_call(
        lambda: service.create_rule(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            command=RuleCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(rule.version)
    return _admin_rule_response(rule)


@router.put(
    "/admin/courses/{course_id}/grades/{grade_id}/rules/{rule_id}",
    response_model=AdminRuleResponse,
)
def update_admin_rule(
    course_id: str,
    grade_id: str,
    rule_id: str,
    payload: AdminRuleRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminRuleResponse:
    rule = _catalog_call(
        lambda: service.update_rule(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            rule_id=rule_id,
            expected_version=_required_admin_version(if_match),
            command=RuleCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(rule.version)
    return _admin_rule_response(rule)


@router.delete(
    "/admin/courses/{course_id}/grades/{grade_id}/rules/{rule_id}",
    response_model=AdminRuleResponse,
)
def inactivate_admin_rule(
    course_id: str,
    grade_id: str,
    rule_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminRuleResponse:
    rule = _catalog_call(
        lambda: service.update_rule(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            rule_id=rule_id,
            expected_version=_required_admin_version(if_match),
            inactivate=True,
        )
    )
    response.headers["ETag"] = _etag(rule.version)
    return _admin_rule_response(rule)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/rules/{rule_id}/activate",
    response_model=AdminRuleResponse,
)
def activate_admin_rule(
    course_id: str,
    grade_id: str,
    rule_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> AdminRuleResponse:
    rule = _catalog_call(
        lambda: service.activate_rule(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            rule_id=rule_id,
            expected_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(rule.version)
    return _admin_rule_response(rule)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/activities",
    response_model=AcademicActivityResponse,
    status_code=201,
)
def create_admin_academic_activity(
    course_id: str,
    grade_id: str,
    payload: AcademicActivityRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityResponse:
    activity = _activity_catalog_call(
        lambda: service.create_activity(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            command=AcademicActivityCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(activity.version)
    return _academic_activity_response(activity)


@router.put(
    "/admin/courses/{course_id}/grades/{grade_id}/activities/{activity_id}",
    response_model=AcademicActivityResponse,
)
def update_admin_academic_activity(
    course_id: str,
    grade_id: str,
    activity_id: str,
    payload: AcademicActivityRequest | None,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityResponse:
    activity = _activity_catalog_call(
        lambda: service.update_activity(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            expected_version=_required_admin_version(if_match),
            command=(
                AcademicActivityCommand(**payload.model_dump())
                if payload is not None
                else None
            ),
            inactivate=payload is None,
        )
    )
    response.headers["ETag"] = _etag(activity.version)
    return _academic_activity_response(activity)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/inactivate",
    response_model=AcademicActivityResponse,
)
def inactivate_admin_academic_activity(
    course_id: str,
    grade_id: str,
    activity_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityResponse:
    activity = _activity_catalog_call(
        lambda: service.update_activity(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            expected_version=_required_admin_version(if_match),
            inactivate=True,
        )
    )
    response.headers["ETag"] = _etag(activity.version)
    return _academic_activity_response(activity)


@router.get(
    "/courses/{course_id}/grades/{grade_id}/activities",
    response_model=list[AcademicActivityResponse],
)
def list_academic_activities(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> list[AcademicActivityResponse]:
    activities = _activity_catalog_call(
        lambda: service.list_activities(current_account, course_id=course_id, grade_id=grade_id)
    )
    return [_academic_activity_response(item) for item in activities]


@router.get(
    "/courses/{course_id}/grades/{grade_id}/rule-types",
    response_model=list[AcademicRuleTypeResponse],
)
def list_academic_rule_types(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> list[AcademicRuleTypeResponse]:
    definitions = _activity_catalog_call(
        lambda: service.list_rule_types(
            current_account, course_id=course_id, grade_id=grade_id
        )
    )
    return [_academic_rule_type_response(item) for item in definitions]


@router.get(
    "/courses/{course_id}/grades/{grade_id}/taxonomies",
    response_model=list[AcademicActivityTaxonomyResponse],
)
def list_academic_activity_taxonomies(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> list[AcademicActivityTaxonomyResponse]:
    taxonomies = _activity_catalog_call(
        lambda: service.list_taxonomies(
            current_account, course_id=course_id, grade_id=grade_id
        )
    )
    return [_academic_activity_taxonomy_response(item) for item in taxonomies]


@router.post(
    "/courses/{course_id}/grades/{grade_id}/approve",
    response_model=AdminGradeResponse,
)
def approve_academic_grade(
    course_id: str,
    grade_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AdminGradeResponse:
    grade = _activity_catalog_call(
        lambda: service.approve_grade(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            expected_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(grade.version)
    return _admin_grade_response(grade)


@router.post(
    "/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/approve",
    response_model=AcademicActivityResponse,
)
def approve_academic_activity(
    course_id: str,
    grade_id: str,
    activity_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityResponse:
    activity = _activity_catalog_call(
        lambda: service.approve_activity(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            expected_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(activity.version)
    return _academic_activity_response(activity)


@router.get(
    "/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/versions",
    response_model=list[AcademicActivityVersionResponse],
)
def list_academic_activity_versions(
    course_id: str,
    grade_id: str,
    activity_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> list[AcademicActivityVersionResponse]:
    versions = _activity_catalog_call(
        lambda: service.list_versions(
            current_account, course_id=course_id, grade_id=grade_id, activity_id=activity_id
        )
    )
    return [_academic_activity_version_response(item) for item in versions]


@router.post(
    "/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/versions",
    response_model=AcademicActivityVersionResponse,
    status_code=201,
)
def create_academic_activity_version(
    course_id: str,
    grade_id: str,
    activity_id: str,
    payload: AcademicActivityVersionRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityVersionResponse:
    version = _activity_catalog_call(
        lambda: service.create_version(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            command=_activity_version_command(payload),
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_activity_version_response(version)


@router.put(
    "/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/versions/{activity_version_id}",
    response_model=AcademicActivityVersionResponse,
)
def update_academic_activity_version(
    course_id: str,
    grade_id: str,
    activity_id: str,
    activity_version_id: str,
    payload: AcademicActivityVersionRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityVersionResponse:
    version = _activity_catalog_call(
        lambda: service.replace_draft_version(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            activity_version_id=activity_version_id,
            expected_state_version=_required_admin_version(if_match),
            command=_activity_version_command(payload),
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_activity_version_response(version)


@router.post(
    "/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/versions/{activity_version_id}/publish",
    response_model=AcademicActivityVersionResponse,
)
def publish_academic_activity_version(
    course_id: str,
    grade_id: str,
    activity_id: str,
    activity_version_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityVersionResponse:
    version = _activity_catalog_call(
        lambda: service.publish_version(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            activity_version_id=activity_version_id,
            expected_state_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_activity_version_response(version)


@router.post(
    "/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/versions/{activity_version_id}/inactivate",
    response_model=AcademicActivityVersionResponse,
)
def inactivate_academic_activity_version(
    course_id: str,
    grade_id: str,
    activity_id: str,
    activity_version_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityVersionResponse:
    version = _activity_catalog_call(
        lambda: service.inactivate_version(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            activity_version_id=activity_version_id,
            expected_state_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_activity_version_response(version)


@router.get(
    "/courses/{course_id}/grades/{grade_id}/activities/{activity_id}/catalog",
    response_model=AcademicActivityCatalogResponse,
)
def read_academic_activity_catalog(
    course_id: str,
    grade_id: str,
    activity_id: str,
    version_id: str | None = Query(default=None),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicActivityCatalogService = Depends(get_academic_activity_catalog_service),
) -> AcademicActivityCatalogResponse:
    catalog = _activity_catalog_call(
        lambda: service.read_catalog(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            version_id=version_id,
        )
    )
    return _academic_activity_catalog_response(catalog)


@router.get(
    "/admin/rule-version-contexts",
    response_model=list[CourseOptionResponse],
)
def list_academic_rule_version_contexts(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> list[CourseOptionResponse]:
    contexts = _rule_version_call(lambda: service.list_contexts(current_account))
    return [
        CourseOptionResponse(
            course_id=course.course_id,
            name=course.name,
            code=course.code,
            active=course.active,
            grades=[_grade_option_response(grade) for grade in grades],
        )
        for course, grades in contexts
    ]


@router.get(
    "/admin/courses/{course_id}/grades/{grade_id}/rule-versions",
    response_model=list[AcademicRuleVersionResponse],
)
def list_academic_rule_versions(
    course_id: str,
    grade_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> list[AcademicRuleVersionResponse]:
    versions = _rule_version_call(
        lambda: service.list_versions(
            current_account, course_id=course_id, grade_id=grade_id
        )
    )
    return [_academic_rule_version_response(version) for version in versions]


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/rule-versions",
    response_model=AcademicRuleVersionResponse,
    status_code=201,
)
def publish_academic_rule_version(
    course_id: str,
    grade_id: str,
    payload: PublishAcademicRuleVersionRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> AcademicRuleVersionResponse:
    version = _rule_version_call(
        lambda: service.publish(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            command=PublishAcademicRuleVersionCommand(**payload.model_dump()),
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_rule_version_response(version)


@router.post(
    "/admin/courses/{course_id}/submission-deadline-policies",
    response_model=SubmissionDeadlinePolicyResponse,
    status_code=201,
)
def configure_submission_deadline(
    course_id: str,
    payload: ConfigureSubmissionDeadlineRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> SubmissionDeadlinePolicyResponse:
    policy = _rule_version_call(
        lambda: service.configure_submission_deadline(
            current_account, course_id=course_id,
            command=ConfigureSubmissionDeadlineCommand(**payload.model_dump()),
        )
    )
    return SubmissionDeadlinePolicyResponse(
        policy_id=policy.policy_id, course_id=policy.course_id,
        months=policy.months, version_number=policy.version_number,
        effective_from=policy.effective_from.isoformat(),
        configured_by=policy.configured_by,
        configured_at=policy.configured_at.isoformat(),
    )


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/rule-versions/{rule_version_id}/review",
    response_model=AcademicRuleVersionResponse,
)
def review_academic_rule_version(
    course_id: str, grade_id: str, rule_version_id: str,
    payload: ReviewAcademicRuleVersionRequest, response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> AcademicRuleVersionResponse:
    version = _rule_version_call(
        lambda: service.review(
            current_account, course_id=course_id, grade_id=grade_id,
            rule_version_id=rule_version_id,
            expected_state_version=_required_admin_version(if_match),
            approve=payload.approve, note=payload.note,
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_rule_version_response(version)


@router.post(
    "/admin/rule-versions/{source_rule_version_id}/copy-to-new-course",
    response_model=AcademicRuleVersionResponse,
    status_code=201,
)
def copy_course_configuration(
    source_rule_version_id: str, payload: CopyCourseConfigurationRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> AcademicRuleVersionResponse:
    version = _rule_version_call(
        lambda: service.copy_to_new_course(
            current_account, source_rule_version_id=source_rule_version_id,
            destination_course_name=payload.destination_course_name,
            destination_course_code=payload.destination_course_code,
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_rule_version_response(version)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/rule-versions/{rule_version_id}/activate",
    response_model=AcademicRuleVersionResponse,
)
def activate_academic_rule_version(
    course_id: str,
    grade_id: str,
    rule_version_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> AcademicRuleVersionResponse:
    version = _rule_version_call(
        lambda: service.activate(
            current_account,
            course_id=course_id,
            grade_id=grade_id,
            rule_version_id=rule_version_id,
            expected_state_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_rule_version_response(version)


@router.post(
    "/admin/courses/{course_id}/grades/{grade_id}/rule-versions/{rule_version_id}/inactivate",
    response_model=AcademicRuleVersionResponse,
)
def inactivate_academic_rule_version(
    course_id: str, grade_id: str, rule_version_id: str, response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicRuleVersionService = Depends(get_academic_rule_version_service),
) -> AcademicRuleVersionResponse:
    version = _rule_version_call(
        lambda: service.inactivate(
            current_account, course_id=course_id, grade_id=grade_id,
            rule_version_id=rule_version_id,
            expected_state_version=_required_admin_version(if_match),
        )
    )
    response.headers["ETag"] = _etag(version.state_version)
    return _academic_rule_version_response(version)


@router.get(
    "/admin/catalog-history/{entity_type}/{entity_id}",
    response_model=list[AdminCatalogHistoryResponse],
)
def list_admin_catalog_history(
    entity_type: str,
    entity_id: str,
    course_id: str | None = Query(default=None),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicCatalogService = Depends(get_academic_catalog_service),
) -> list[AdminCatalogHistoryResponse]:
    history = _catalog_call(
        lambda: service.list_history(
            current_account,
            entity_type=entity_type,
            entity_id=entity_id,
            course_id=course_id,
        )
    )
    return [_admin_history_response(entry) for entry in history]


@router.get("/profile", response_model=AcademicProfileResponse)
def read_own_academic_profile(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicProfileService = Depends(get_academic_profile_service),
) -> AcademicProfileResponse:
    try:
        profile = service.get_profile_for_student(current_account)
    except InvalidAcademicProfileError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if profile is None:
        raise HTTPException(status_code=404, detail="Perfil acadêmico não cadastrado.")
    return _profile_response(profile, service)


@router.put("/profile", response_model=AcademicProfileResponse)
def upsert_own_academic_profile(
    payload: AcademicProfileRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicProfileService = Depends(get_academic_profile_service),
) -> AcademicProfileResponse:
    try:
        profile = service.upsert_profile_for_student(
            current_account,
            UpsertAcademicProfileCommand(**payload.model_dump()),
        )
    except DuplicateEnrollmentError as exc:
        raise HTTPException(status_code=409, detail="Matrícula já cadastrada.") from exc
    except InvalidAcademicProfileError as exc:
        status_code = 403 if "Apenas contas de aluno" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    return _profile_response(profile, service)


@router.post("/binding", response_model=AcademicBindingResponse)
def submit_own_enrollment_binding(
    payload: AcademicBindingRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> AcademicBindingResponse:
    try:
        binding = service.submit_enrollment(
            current_account, SubmitEnrollmentCommand(enrollment=payload.enrollment)
        )
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidAcademicBindingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _academic_binding_response(binding)


@router.get("/binding", response_model=AcademicBindingResponse)
def read_own_enrollment_binding(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> AcademicBindingResponse:
    try:
        binding = service.get_binding_for_student(current_account)
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if binding is None:
        raise HTTPException(status_code=404, detail="Vínculo acadêmico não cadastrado.")
    return _academic_binding_response(binding)


@router.get("/validators/bindings", response_model=list[AcademicBindingResponse])
def list_validator_bindings(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> list[AcademicBindingResponse]:
    try:
        bindings = service.list_pending_bindings(current_account)
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_academic_binding_response(binding) for binding in bindings]


@router.post(
    "/validators/bindings/{binding_id}/decision",
    response_model=AcademicBindingResponse,
)
def decide_validator_binding(
    binding_id: str,
    payload: AcademicBindingDecisionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> AcademicBindingResponse:
    try:
        binding = service.decide_binding(
            current_account,
            binding_id,
            ConfirmBindingCommand(
                decision=payload.decision,
                course_id=payload.course_id,
                initial_grade_id=payload.initial_grade_id,
                current_grade_id=payload.current_grade_id,
                admission_year=payload.admission_year,
                current_period=payload.current_period,
                academic_status=payload.academic_status,
                reason=payload.reason,
            ),
        )
    except AcademicBindingNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (InvalidAcademicBindingError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _academic_binding_response(binding)


@router.post("/migrations", response_model=CurriculumMigrationResponse)
def request_own_curriculum_migration(
    payload: CurriculumMigrationRequestModel,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> CurriculumMigrationResponse:
    try:
        request = service.request_migration(
            current_account,
            RequestCurriculumMigrationCommand(
                target_grade_id=payload.target_grade_id,
                justification=payload.justification,
            ),
        )
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidCurriculumMigrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _curriculum_migration_response(request)


@router.get("/migrations", response_model=list[CurriculumMigrationResponse])
def list_own_curriculum_migrations(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> list[CurriculumMigrationResponse]:
    try:
        requests = service.list_migrations_for_student(current_account)
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_curriculum_migration_response(request) for request in requests]


@router.get(
    "/migrations/eligible-destinations",
    response_model=list[CurriculumMigrationDestinationResponse],
)
def list_own_curriculum_migration_destinations(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> list[CurriculumMigrationDestinationResponse]:
    try:
        grades = service.list_eligible_migration_destinations(current_account)
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [
        CurriculumMigrationDestinationResponse(grade_id=grade.grade_id, name=grade.name)
        for grade in grades
    ]


@router.get("/migrations/{request_id}", response_model=CurriculumMigrationResponse)
def read_own_curriculum_migration(
    request_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> CurriculumMigrationResponse:
    try:
        request = service.get_migration_for_student(current_account, request_id)
    except CurriculumMigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return _curriculum_migration_response(request)


@router.post(
    "/migrations/{request_id}/complement",
    response_model=CurriculumMigrationResponse,
)
def complement_own_curriculum_migration(
    request_id: str,
    payload: CurriculumMigrationComplementRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> CurriculumMigrationResponse:
    try:
        request = service.complement_migration(
            current_account, request_id, payload.complement
        )
    except CurriculumMigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidCurriculumMigrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _curriculum_migration_response(request)


@router.post("/migrations/{request_id}/cancel", response_model=CurriculumMigrationResponse)
def cancel_own_curriculum_migration(
    request_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> CurriculumMigrationResponse:
    try:
        request = service.cancel_migration(current_account, request_id)
    except CurriculumMigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidCurriculumMigrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _curriculum_migration_response(request)


@router.get(
    "/validators/migrations",
    response_model=list[CurriculumMigrationResponse],
)
def list_validator_curriculum_migrations(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> list[CurriculumMigrationResponse]:
    try:
        requests = service.list_migrations_for_validator(current_account)
    except (AcademicBindingPermissionError, ValidatorCourseScopePermissionError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_curriculum_migration_response(request) for request in requests]


@router.post(
    "/validators/migrations/{request_id}/decision",
    response_model=CurriculumMigrationResponse,
)
def decide_validator_curriculum_migration(
    request_id: str,
    payload: CurriculumMigrationDecisionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicBindingService = Depends(get_academic_binding_service),
) -> CurriculumMigrationResponse:
    try:
        request = service.decide_migration(
            current_account,
            request_id,
            state=payload.state,
            justification=payload.justification,
        )
    except CurriculumMigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicBindingPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidCurriculumMigrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _curriculum_migration_response(request)


@router.get("/courses", response_model=list[CourseOptionResponse])
def list_active_courses(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicProfileService = Depends(get_academic_profile_service),
) -> list[CourseOptionResponse]:
    try:
        courses = service.list_active_courses_with_grades(current_account)
    except InvalidAcademicProfileError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return [
        CourseOptionResponse(
            course_id=course.course_id,
            name=course.name,
            code=course.code,
            active=course.active,
            grades=[_grade_option_response(grade) for grade in grades],
        )
        for course, grades in courses
    ]


@router.get("/validators/me/courses", response_model=list[ValidatorCourseResponse])
def list_own_validator_courses(
    current_account: UserAccount = Depends(get_current_account),
    service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
) -> list[ValidatorCourseResponse]:
    try:
        courses = service.list_courses_for_validator(current_account)
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_validator_course_response(course) for course in courses]


@router.get(
    "/validators/{validator_user_id}/courses",
    response_model=list[ValidatorCourseResponse],
)
def list_validator_courses_as_admin(
    validator_user_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> list[ValidatorCourseResponse]:
    try:
        privilege_service.require_manager(current_account)
        courses = service.list_courses_for_validator_as_admin(
            current_account,
            validator_user_id=validator_user_id,
        )
    except (ValidatorCourseScopePermissionError, PrivilegePermissionError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValidatorCourseScopeNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidValidatorCourseScopeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return [_validator_course_response(course) for course in courses]


@router.get("/curricular-context", response_model=CurricularContextResponse)
def read_own_curricular_context(
    current_account: UserAccount = Depends(get_current_account),
    service: CurricularContextService = Depends(get_curricular_context_service),
) -> CurricularContextResponse:
    try:
        context = service.get_context_for_student(current_account)
    except InvalidAcademicProfileError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return _curricular_context_response(context)


@router.get("/student-dashboard")
def read_own_student_dashboard(
    response: Response,
    reference_semester: str | None = Query(default=None, max_length=6),
    current_account: UserAccount = Depends(get_current_account),
    service: CurricularContextService = Depends(get_curricular_context_service),
    dashboard_service: AcademicDashboardService = Depends(get_academic_dashboard_service),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    try:
        envelope = dashboard_service.build(
            current_account,
            dashboard_type="STUDENT",
            filters={"reference_semester": reference_semester},
        )
        summary = service.get_dashboard_summary_for_student(current_account)
    except InvalidAcademicProfileError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except DashboardError as exc:
        raise HTTPException(
            status_code=exc.status,
            detail={
                "code": exc.code,
                "message": str(exc),
                "correlation_id": get_correlation_id(),
                "field_errors": exc.field_errors,
            },
            headers={"Cache-Control": "no-store"},
        ) from exc

    legacy = _student_dashboard_summary_response(summary).model_dump(mode="json")
    return {**legacy, **envelope}


@router.get(
    "/certificate-metadata/options",
    response_model=CertificateMetadataOptionsResponse,
)
def read_certificate_metadata_options(
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> CertificateMetadataOptionsResponse:
    try:
        options = service.get_options_for_student(current_account)
    except InvalidCertificateMetadataError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return _certificate_metadata_options_response(options)


@router.get("/certificates", response_model=list[SubmittedCertificateSummaryResponse])
def list_submitted_certificates(
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> list[SubmittedCertificateSummaryResponse]:
    try:
        certificates = service.list_submitted_certificates_for_student(current_account)
    except InvalidCertificateMetadataError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return [
        _submitted_certificate_summary_response(certificate)
        for certificate in certificates
    ]


@router.get(
    "/certificates/{certificate_id}/revisions",
    response_model=list[CertificateRevisionResponse],
)
def list_own_certificate_revisions(
    certificate_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> list[CertificateRevisionResponse]:
    try:
        revisions = service.list_certificate_revisions_for_student(
            current_account, certificate_id=certificate_id
        )
    except InvalidCertificateMetadataError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_certificate_revision_response(revision) for revision in revisions]


@router.get("/certificates/{certificate_id}/revisions/{revision_id}/file")
def read_own_certificate_revision_file(
    certificate_id: str,
    revision_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> Response:
    try:
        certificate_file = service.get_certificate_revision_file_for_student(
            current_account,
            certificate_id=certificate_id,
            revision_id=revision_id,
        )
    except InvalidCertificateMetadataError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (
        CertificateEvidenceUnavailableError,
        CertificateEvidenceConsistencyError,
    ) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if certificate_file is None:
        raise HTTPException(
            status_code=404,
            detail="Comprovante da revisão não encontrado.",
        )
    return _validator_certificate_file_response(certificate_file)


@router.get("/certificates/{certificate_id}/revisions/{revision_id}/files/{file_id}")
def read_own_certificate_revision_file_item(
    certificate_id: str,
    revision_id: str,
    file_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> Response:
    try:
        certificate_file = service.get_certificate_revision_file_for_student(
            current_account, certificate_id=certificate_id,
            revision_id=revision_id, file_id=file_id,
        )
    except InvalidCertificateMetadataError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CertificateEvidenceUnavailableError, CertificateEvidenceConsistencyError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if certificate_file is None:
        raise HTTPException(status_code=404, detail="Comprovante da revisão não encontrado.")
    return _validator_certificate_file_response(certificate_file)


@router.get(
    "/certificates/{certificate_id}/timeline",
    response_model=list[AcademicTimelineEntryResponse],
)
def list_own_certificate_timeline(
    certificate_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> list[AcademicTimelineEntryResponse]:
    try:
        entries = service.list_certificate_timeline_for_student(
            current_account, certificate_id=certificate_id
        )
    except InvalidCertificateMetadataError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_academic_timeline_entry_response(entry) for entry in entries]


@router.get("/validator-queue", response_model=list[ValidatorQueueCertificateResponse])
def list_validator_queue_certificates(
    limit: int = Query(default=50, ge=1, le=100),
    student: str | None = Query(default=None, max_length=80),
    reference_semester: str | None = Query(default=None, min_length=6, max_length=6),
    category_nature: Literal["AC"] | None = None,
    grade: str | None = Query(default=None, max_length=80),
    docente_status: CertificateDocenteStatus | None = None,
    institutional_status: CertificateInstitutionalStatus | None = None,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
) -> list[ValidatorQueueCertificateResponse]:
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(current_account)
        certificates = service.list_validator_queue_certificates(
            current_account,
            course_ids=course_ids,
            filters=ValidatorQueueFilters(
                student=student,
                reference_semester=reference_semester,
                category_nature=(
                    CurricularRequirementNature.AC if category_nature else None
                ),
                grade=grade,
                docente_status=docente_status,
                institutional_status=institutional_status,
            ),
            limit=limit,
        )
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidValidatorQueueFilterError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except InvalidValidatorQueueAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return [
        _validator_queue_certificate_response(certificate)
        for certificate in certificates
    ]


@router.get(
    "/validator-certificates/{certificate_id}",
    response_model=(
        ValidatorCertificateDetailResponse | AdministrativeCertificateDetailResponse
    ),
)
def read_validator_certificate_detail(
    certificate_id: str,
    request: Request,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
) -> ValidatorCertificateDetailResponse:
    try:
        reports_repository = AcademicReportsRepository(request.app.state.database_dsn)
        grants = reports_repository.capabilities(current_account.user_id)
        report_only = current_account.profile is UserProfile.ADMINISTRADOR or (
            Capability.VIEW_OPERATIONAL_REPORTS in grants
            and Capability.VALIDATE_CERTIFICATES not in grants
        )
        if report_only:
            course_ids = reports_repository.authorize(
                current_account, Capability.VIEW_OPERATIONAL_REPORTS
            )
            required_capability = Capability.VIEW_OPERATIONAL_REPORTS
        else:
            course_ids = scope_service.list_active_course_ids_for_validator(current_account)
            required_capability = Capability.VALIDATE_CERTIFICATES
        certificate = service.get_validator_certificate_detail(
            current_account,
            certificate_id=certificate_id,
            course_ids=course_ids,
            required_capability=required_capability,
        )
    except ReportAuthorizationError as exc:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "CAPABILITY_REQUIRED",
                "message": str(exc),
                "correlation_id": get_correlation_id(),
                "field_errors": [],
            },
        ) from exc
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidValidatorQueueAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if certificate is None:
        raise HTTPException(
            status_code=404,
            detail="Certificado submetido não encontrado para análise docente.",
        )

    if report_only:
        return _administrative_certificate_detail_response(certificate)

    assessments = reports_repository.duplicate_assessments(certificate_id)
    assessment_payloads = [_duplicate_assessment_response(row) for row in assessments]
    current_assessment = next(
        (item for item, row in zip(assessment_payloads, assessments) if str(row["revision_id"]) == str(certificate.revision_id)),
        None,
    )
    if certificate.revision_id:
        response.headers["ETag"] = f'"revision:{certificate.revision_id}"'
    return _validator_certificate_detail_response(
        certificate,
        duplicate_assessment=current_assessment,
        duplicate_assessment_history=assessment_payloads,
        legacy_duplicate_without_assessment=(certificate.docente_status is CertificateDocenteStatus.DUPLICADO and current_assessment is None),
    )


@router.get(
    "/validator-certificates/{certificate_id}/revisions",
    response_model=list[CertificateRevisionResponse],
)
def list_validator_certificate_revisions(
    certificate_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(get_validator_course_scope_service),
) -> list[CertificateRevisionResponse]:
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(current_account)
        revisions = service.list_certificate_revisions_for_validator(
            current_account, certificate_id=certificate_id, course_ids=course_ids
        )
    except (ValidatorCourseScopePermissionError, InvalidValidatorQueueAccessError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_certificate_revision_response(revision) for revision in revisions]


@router.get(
    "/validator-certificates/{certificate_id}/comparisons/{target_certificate_id}",
    response_model=OV203ComparisonResponse,
)
def compare_validator_certificates(
    certificate_id: str,
    target_certificate_id: str,
    base_revision_id: str = Query(..., min_length=1),
    target_revision_id: str = Query(..., min_length=1),
    current_account: UserAccount = Depends(get_current_account),
    scope_service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
    service: OV203ComparisonService = Depends(get_ov2_03_comparison_service),
) -> OV203ComparisonResponse:
    if certificate_id == target_certificate_id and base_revision_id == target_revision_id:
        raise HTTPException(
            status_code=422,
            detail="A revisao base e a revisao alvo devem ser distintas.",
        )
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(current_account)
        if not course_ids:
            raise ValidatorCourseScopePermissionError(
                "Validador sem escopo ativo para este curso."
            )
        result = service.compare(
            current_account,
            certificate_id=certificate_id,
            target_certificate_id=target_certificate_id,
            base_revision_id=base_revision_id,
            target_revision_id=target_revision_id,
            course_ids=course_ids,
            correlation_id=get_correlation_id(),
        )
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ComparisonResourceNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Comparacao nao encontrada.") from exc
    except ComparisonAuditPersistenceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if result is None:
        raise HTTPException(status_code=404, detail="Comparacao nao encontrada.")
    return OV203ComparisonResponse(**result.as_dict())


@router.get(
    "/validator-certificates/{certificate_id}/revisions/{revision_id}/file"
)
def read_validator_certificate_revision_file(
    certificate_id: str,
    revision_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(get_validator_course_scope_service),
) -> Response:
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(current_account)
        certificate_file = service.get_certificate_revision_file_for_validator(
            current_account,
            certificate_id=certificate_id,
            revision_id=revision_id,
            course_ids=course_ids,
        )
    except (ValidatorCourseScopePermissionError, InvalidValidatorQueueAccessError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (
        CertificateEvidenceUnavailableError,
        CertificateEvidenceConsistencyError,
    ) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if certificate_file is None:
        raise HTTPException(
            status_code=404,
            detail="Comprovante da revisão não encontrado.",
        )
    return _validator_certificate_file_response(certificate_file)


@router.get("/validator-certificates/{certificate_id}/revisions/{revision_id}/files/{file_id}")
def read_validator_certificate_revision_file_item(
    certificate_id: str,
    revision_id: str,
    file_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(get_validator_course_scope_service),
) -> Response:
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(current_account)
        certificate_file = service.get_certificate_revision_file_for_validator(
            current_account, certificate_id=certificate_id, revision_id=revision_id,
            course_ids=course_ids, file_id=file_id,
        )
    except (ValidatorCourseScopePermissionError, InvalidValidatorQueueAccessError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CertificateEvidenceUnavailableError, CertificateEvidenceConsistencyError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if certificate_file is None:
        raise HTTPException(status_code=404, detail="Comprovante da revisão não encontrado.")
    return _validator_certificate_file_response(certificate_file)


@router.get(
    "/validator-certificates/{certificate_id}/timeline",
    response_model=list[AcademicTimelineEntryResponse],
)
def list_validator_certificate_timeline(
    certificate_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(get_validator_course_scope_service),
) -> list[AcademicTimelineEntryResponse]:
    try:
        course_ids = scope_service.list_active_course_ids_for_any_capability(
            current_account,
            frozenset({
                Capability.VALIDATE_CERTIFICATES,
                Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
            }),
        )
        entries = service.list_certificate_timeline_for_validator(
            current_account, certificate_id=certificate_id, course_ids=course_ids
        )
    except (ValidatorCourseScopePermissionError, InvalidValidatorQueueAccessError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_academic_timeline_entry_response(entry) for entry in entries]


@router.post(
    "/validator-certificates/{certificate_id}/decision",
    response_model=ValidatorCertificateDetailResponse,
)
def decide_validator_certificate(
    certificate_id: str,
    payload: ValidatorCertificateDecisionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
) -> ValidatorCertificateDetailResponse:
    if payload.decision == CertificateDocenteStatus.DUPLICADO.value:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "USE_DUPLICATE_DECISION_ENDPOINT",
                "message": "Use o endpoint próprio de decisão de duplicidade.",
                "correlation_id": get_correlation_id(),
                "field_errors": [{"field": "decision", "code": "DUPLICADO_NOT_ALLOWED"}],
            },
        )
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(
            current_account
        )
        certificate = service.decide_validator_certificate(
            current_account,
            certificate_id=certificate_id,
            course_ids=course_ids,
            decision=payload.decision,
            homologated_hours=payload.homologated_hours,
            justification=payload.justification,
            final_category_id=payload.final_category_id,
            final_subtype=payload.final_subtype,
        )
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidValidatorQueueAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (InvalidCertificateDecisionError, InvalidCertificateMetadataError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CertificateVersionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if certificate is None:
        raise HTTPException(
            status_code=404,
            detail="Certificado submetido não encontrado para decisão docente.",
        )

    return _validator_certificate_detail_response(certificate)


@router.get(
    "/validator-certificates/{certificate_id}/institutional",
    response_model=ValidatorInstitutionalContextResponse,
)
def read_validator_institutional_context(
    certificate_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(get_validator_course_scope_service),
) -> ValidatorInstitutionalContextResponse:
    try:
        course_ids = scope_service.list_active_course_ids_for_capability(
            current_account, Capability.MANAGE_INSTITUTIONAL_FOLLOWUP
        )
        certificate = service.get_validator_institutional_context(
            current_account,
            certificate_id=certificate_id,
            course_ids=course_ids,
        )
    except (ValidatorCourseScopePermissionError, InvalidValidatorQueueAccessError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if certificate is None:
        raise HTTPException(
            status_code=404,
            detail="Certificado não encontrado para acompanhamento institucional.",
        )
    return _validator_institutional_context_response(certificate)


@router.post(
    "/validator-certificates/{certificate_id}/institutional-forwarding",
    response_model=ValidatorInstitutionalContextResponse,
)
def register_validator_institutional_forwarding(
    certificate_id: str,
    payload: ValidatorInstitutionalForwardingRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
) -> ValidatorInstitutionalContextResponse:
    try:
        course_ids = scope_service.list_active_course_ids_for_capability(
            current_account, Capability.MANAGE_INSTITUTIONAL_FOLLOWUP
        )
        certificate = service.register_validator_institutional_forwarding(
            current_account,
            certificate_id=certificate_id,
            course_ids=course_ids,
            command=RegisterInstitutionalForwardingCommand(**payload.model_dump()),
        )
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidValidatorQueueAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidInstitutionalForwardingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if certificate is None:
        raise HTTPException(
            status_code=404,
            detail="Certificado submetido não encontrado para encaminhamento institucional.",
        )

    return _validator_institutional_context_response(certificate)


@router.patch(
    "/validator-certificates/{certificate_id}/institutional-forwarding",
    response_model=ValidatorInstitutionalContextResponse,
)
def update_validator_institutional_status(
    certificate_id: str,
    payload: ValidatorInstitutionalStatusRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
) -> ValidatorInstitutionalContextResponse:
    try:
        course_ids = scope_service.list_active_course_ids_for_capability(
            current_account, Capability.MANAGE_INSTITUTIONAL_FOLLOWUP
        )
        certificate = service.update_validator_institutional_status(
            current_account,
            certificate_id=certificate_id,
            course_ids=course_ids,
            command=UpdateInstitutionalStatusCommand(**payload.model_dump()),
        )
    except ValidatorCourseScopePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidValidatorQueueAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidInstitutionalForwardingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if certificate is None:
        raise HTTPException(
            status_code=404,
            detail="Certificado submetido não encontrado para acompanhamento institucional.",
        )

    return _validator_institutional_context_response(certificate)


@router.get("/validator-certificates/{certificate_id}/file")
def read_validator_certificate_file(
    certificate_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
) -> Response:
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(
            current_account
        )
        certificate_file = service.get_validator_certificate_file(
            current_account,
            certificate_id=certificate_id,
            course_ids=course_ids,
        )
    except ValidatorCourseScopePermissionError as exc:
        if current_account.profile is UserProfile.ALUNO:
            service.record_denied_student_download(
                current_account,
                certificate_id=certificate_id,
            )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidValidatorQueueAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (
        CertificateEvidenceUnavailableError,
        CertificateEvidenceConsistencyError,
    ) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if certificate_file is None:
        raise HTTPException(
            status_code=404,
            detail="Arquivo comprobatório não encontrado para este certificado.",
        )

    return _validator_certificate_file_response(certificate_file)


@router.get("/validator-certificates/{certificate_id}/files/{file_id}")
def read_validator_certificate_file_item(
    certificate_id: str,
    file_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(get_validator_course_scope_service),
) -> Response:
    try:
        course_ids = scope_service.list_active_course_ids_for_validator(current_account)
        certificate_file = service.get_validator_certificate_file(
            current_account, certificate_id=certificate_id,
            course_ids=course_ids, file_id=file_id,
        )
    except (ValidatorCourseScopePermissionError, InvalidValidatorQueueAccessError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CertificateEvidenceUnavailableError, CertificateEvidenceConsistencyError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if certificate_file is None:
        raise HTTPException(status_code=404, detail="Arquivo comprobatório não encontrado.")
    return _validator_certificate_file_response(certificate_file)


@router.get("/notifications", response_model=list[NotificationEventResponse])
def list_own_notifications(
    current_account: UserAccount = Depends(get_current_account),
    service: NotificationService = Depends(get_notification_service),
    certificate_service: CertificateMetadataService = Depends(get_certificate_metadata_service),
    scope_service: ValidatorCourseScopeService = Depends(get_validator_course_scope_service),
) -> list[NotificationEventResponse]:
    try:
        if current_account.profile is UserProfile.ALUNO:
            certificate_service.list_submitted_certificates_for_student(current_account)
            events = service.list_for_recipient(current_account.user_id)
        elif current_account.profile is UserProfile.VALIDADOR:
            course_ids = scope_service.list_active_course_ids_for_any_capability(
                current_account,
                frozenset({
                    Capability.VALIDATE_CERTIFICATES,
                    Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
                }),
            )
            event_types = certificate_service.notification_event_types_for_validator(
                current_account
            )
            events = service.list_for_recipient(
                current_account.user_id,
                course_ids=course_ids,
                event_types=event_types,
            )
        else:
            raise HTTPException(status_code=403, detail="Conta sem autorização para notificações acadêmicas.")
    except (InvalidCertificateMetadataError, ValidatorCourseScopePermissionError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [_notification_event_response(event) for event in events]


@router.post("/certificate-metadata", response_model=CertificateMetadataResponse)
def create_certificate_metadata(
    payload: CertificateMetadataRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> CertificateMetadataResponse:
    try:
        draft = service.create_metadata_for_student(
            current_account,
            CreateCertificateMetadataCommand(
                **payload.model_dump(exclude={"category_nature"}),
            ),
        )
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidCertificateMetadataError as exc:
        status_code = 403 if "Apenas contas de aluno" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    response.headers["ETag"] = _etag(draft.version)
    return _certificate_metadata_response(draft)


@router.get("/certificate-metadata/current", response_model=CertificateMetadataResponse)
def read_current_certificate_metadata(
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> CertificateMetadataResponse:
    try:
        draft = service.get_resumable_metadata_for_student(current_account)
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if draft is None:
        raise HTTPException(status_code=404, detail="Rascunho editável não encontrado.")
    response.headers["ETag"] = _etag(draft.version)
    return _certificate_metadata_response(draft)


@router.get("/certificate-metadata/{metadata_id}", response_model=CertificateMetadataResponse)
def read_certificate_metadata(metadata_id: str, response: Response, current_account: UserAccount = Depends(get_current_account), service: CertificateMetadataService = Depends(get_certificate_metadata_service)) -> CertificateMetadataResponse:
    try:
        draft = service.get_metadata_for_student(current_account, metadata_id=metadata_id)
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=404, detail="Rascunho não encontrado.") from exc
    response.headers["ETag"] = _etag(draft.version)
    return _certificate_metadata_response(draft)


@router.put("/certificate-metadata/{metadata_id}", response_model=CertificateMetadataResponse)
def update_certificate_metadata(metadata_id: str, payload: CertificateMetadataRequest, response: Response, if_match: str | None = Header(default=None, alias="If-Match"), current_account: UserAccount = Depends(get_current_account), service: CertificateMetadataService = Depends(get_certificate_metadata_service)) -> CertificateMetadataResponse:
    expected = _required_version(if_match)
    try:
        draft = service.update_metadata_for_student(current_account, metadata_id=metadata_id, expected_version=expected, command=CreateCertificateMetadataCommand(**payload.model_dump(exclude={"category_nature"})))
    except CertificateVersionConflictError as exc:
        raise HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": str(exc)}) from exc
    except CertificateDraftStateError as exc:
        raise HTTPException(status_code=409, detail={"code": "DRAFT_STATE_DENIED", "message": str(exc)}) from exc
    except (StudentCertificateAuthorizationError, InvalidCertificateMetadataError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response.headers["ETag"] = _etag(draft.version)
    return _certificate_metadata_response(draft)


@router.post("/certificate-metadata/{metadata_id}/withdraw", response_model=CertificateMetadataResponse)
def withdraw_certificate(metadata_id: str, response: Response, if_match: str | None = Header(default=None, alias="If-Match"), current_account: UserAccount = Depends(get_current_account), service: CertificateMetadataService = Depends(get_certificate_metadata_service)) -> CertificateMetadataResponse:
    expected = _required_version(if_match)
    try:
        draft = service.withdraw_for_student(current_account, metadata_id=metadata_id, expected_version=expected)
    except CertificateVersionConflictError as exc:
        raise HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": str(exc)}) from exc
    except CertificateDraftStateError as exc:
        raise HTTPException(status_code=409, detail={"code": "DRAFT_STATE_DENIED", "message": str(exc)}) from exc
    response.headers["ETag"] = _etag(draft.version)
    return _certificate_metadata_response(draft)


@router.put(
    "/validators/{validator_user_id}/courses/{course_id}",
    response_model=ValidatorCourseAssignmentResponse,
)
def assign_validator_course(
    validator_user_id: str,
    course_id: str,
    response: Response,
    payload: ValidatorCourseAssignmentRequest | None = None,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> ValidatorCourseAssignmentResponse:
    payload = payload or ValidatorCourseAssignmentRequest()
    try:
        privilege_service.require_manager(current_account)
        state = privilege_service.execute(
            current_account,
            target_user_id=validator_user_id,
            expected_version=_required_admin_version(if_match),
            command=PrivilegeCommand(
                operation=PrivilegeOperation.GRANT,
                kind=PrivilegeKind.COURSE,
                value=course_id,
                can_parameterize_rules=payload.can_parameterize_rules,
                valid_from=payload.valid_from,
                valid_to=payload.valid_to,
            ),
        )
        assignment = service.get_validator_course_assignment_as_admin(
            current_account,
            validator_user_id=validator_user_id,
            course_id=course_id,
        )
    except (ValidatorCourseScopePermissionError, PrivilegePermissionError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValidatorCourseScopeNotFoundError, PrivilegeTargetNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (InvalidValidatorCourseScopeError, PrivilegeTargetInapplicableError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PrivilegeVersionConflictError as exc:
        raise HTTPException(
            status_code=412,
            detail={"code": "VERSION_CONFLICT", "message": str(exc)},
        ) from exc
    response.headers["ETag"] = f'"{state.version}"'
    return _validator_course_assignment_response(assignment)


@router.get(
    "/validators/{validator_user_id}/courses/{course_id}",
    response_model=ValidatorCourseAssignmentResponse,
)
def read_validator_course_assignment(
    validator_user_id: str,
    course_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> ValidatorCourseAssignmentResponse:
    try:
        privilege_service.require_manager(current_account)
        assignment = service.get_validator_course_assignment_as_admin(
            current_account,
            validator_user_id=validator_user_id,
            course_id=course_id,
        )
    except (ValidatorCourseScopePermissionError, PrivilegePermissionError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValidatorCourseScopeNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidValidatorCourseScopeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _validator_course_assignment_response(assignment)


@router.delete(
    "/validators/{validator_user_id}/courses/{course_id}",
    response_model=ValidatorCourseAssignmentResponse,
)
def deactivate_validator_course(
    validator_user_id: str,
    course_id: str,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: ValidatorCourseScopeService = Depends(
        get_validator_course_scope_service
    ),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> ValidatorCourseAssignmentResponse:
    try:
        privilege_service.require_manager(current_account)
        state = privilege_service.execute(
            current_account,
            target_user_id=validator_user_id,
            expected_version=_required_admin_version(if_match),
            command=PrivilegeCommand(
                operation=PrivilegeOperation.REVOKE,
                kind=PrivilegeKind.COURSE,
                value=course_id,
            ),
        )
        assignment = service.get_validator_course_assignment_as_admin(
            current_account,
            validator_user_id=validator_user_id,
            course_id=course_id,
        )
    except (ValidatorCourseScopePermissionError, PrivilegePermissionError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValidatorCourseScopeNotFoundError, PrivilegeTargetNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (InvalidValidatorCourseScopeError, PrivilegeTargetInapplicableError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PrivilegeVersionConflictError as exc:
        raise HTTPException(
            status_code=412,
            detail={"code": "VERSION_CONFLICT", "message": str(exc)},
        ) from exc
    response.headers["ETag"] = f'"{state.version}"'
    return _validator_course_assignment_response(assignment)


@router.get(
    "/certificate-metadata/{metadata_id}/files",
    response_model=CertificateEvidenceCollectionResponse,
)
def list_certificate_files(
    metadata_id: str,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> CertificateEvidenceCollectionResponse:
    try:
        draft, files = service.list_files_for_student(
            current_account, metadata_id=metadata_id
        )
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if draft.version is None:
        raise HTTPException(status_code=409, detail={"code": "DRAFT_STATE_DENIED", "message": "Rascunho sem versão editável."})
    response.headers["ETag"] = _etag(draft.version)
    return CertificateEvidenceCollectionResponse(
        metadata_id=metadata_id,
        version=draft.version,
        files=[_certificate_evidence_file_response(item) for item in files],
    )


@router.delete("/certificate-metadata/{metadata_id}/files/{file_id}", status_code=204)
def detach_certificate_file(
    metadata_id: str,
    file_id: str,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> Response:
    try:
        version = service.detach_file_for_student(
            current_account,
            metadata_id=metadata_id,
            file_id=file_id,
            expected_version=_required_version(if_match),
        )
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CertificateVersionConflictError as exc:
        raise HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": str(exc)}) from exc
    return Response(status_code=204, headers={"ETag": _etag(version)})


@router.get("/certificate-metadata/{metadata_id}/files/{file_id}")
def read_current_certificate_file(
    metadata_id: str,
    file_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> Response:
    try:
        certificate_file = service.get_current_file_for_student(
            current_account, metadata_id=metadata_id, file_id=file_id
        )
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CertificateEvidenceUnavailableError, CertificateEvidenceConsistencyError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if certificate_file is None:
        raise HTTPException(status_code=404, detail="Comprovante não encontrado.")
    return _validator_certificate_file_response(certificate_file)


@router.post(
    "/certificate-metadata/{metadata_id}/files/{file_id}/ocr",
    response_model=CertificateOcrResponse,
)
def extract_certificate_file_ocr(
    metadata_id: str,
    file_id: str,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> CertificateOcrResponse:
    try:
        draft, reference, result = service.extract_file_ocr_for_student(
            current_account,
            metadata_id=metadata_id,
            file_id=file_id,
            expected_version=_required_version(if_match),
        )
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=404, detail="Rascunho ou arquivo não encontrado.") from exc
    except CertificateVersionConflictError as exc:
        raise HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": str(exc)}) from exc
    except CertificateDraftStateError as exc:
        raise HTTPException(status_code=409, detail={"code": "DRAFT_STATE_DENIED", "message": str(exc)}) from exc
    except OcrDisabledError as exc:
        raise HTTPException(status_code=503, detail={"code": "OCR_UNAVAILABLE", "message": str(exc)}) from exc
    except OcrTimeoutError as exc:
        raise HTTPException(status_code=504, detail={"code": "OCR_TIMEOUT", "message": str(exc)}) from exc
    except OcrFormatError as exc:
        raise HTTPException(status_code=415, detail={"code": "OCR_INVALID_FORMAT", "message": str(exc)}) from exc
    except OcrLimitError as exc:
        raise HTTPException(status_code=422, detail={"code": "OCR_LIMIT", "message": str(exc)}) from exc
    except CertificateEvidenceUnavailableError as exc:
        raise HTTPException(status_code=503, detail={"code": "OCR_EVIDENCE_UNAVAILABLE", "message": str(exc)}) from exc
    except OcrError as exc:
        raise HTTPException(status_code=503, detail={"code": "OCR_FAILURE", "message": str(exc)}) from exc
    if draft.version is None:
        raise HTTPException(status_code=409, detail={"code": "DRAFT_STATE_DENIED", "message": "Rascunho sem versão editável."})
    return CertificateOcrResponse(
        metadata_id=draft.metadata_id,
        file_id=reference.file_id,
        base_version=draft.version,
        engine=result.engine,
        model=result.model,
        state=result.state,
        duration_ms=result.duration_ms,
        suggestions=[
            CertificateOcrSuggestionResponse(
                field=item.field,
                value=item.value,
                file_id=reference.file_id,
                pages=list(item.pages),
                state=item.state,
            )
            for item in result.suggestions
        ],
    )


@router.post(
    "/certificate-metadata/{metadata_id}/file",
    response_model=CertificateFileUploadResponse,
    status_code=201,
)
async def upload_certificate_file(
    metadata_id: str,
    request: Request,
    response: Response,
    x_sgi_filename: str = Header(..., alias="X-SGI-Filename"),
    content_type: str | None = Header(default=None, alias="Content-Type"),
    content_length: str | None = Header(default=None, alias="Content-Length"),
    if_match: str | None = Header(default=None, alias="If-Match"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> CertificateFileUploadResponse:
    if if_match is None:
        raise HTTPException(status_code=428, detail={"code": "PRECONDITION_REQUIRED", "message": "Informe If-Match com a versão do rascunho."})
    if idempotency_key is None:
        raise HTTPException(status_code=428, detail={"code": "PRECONDITION_REQUIRED", "message": "Informe Idempotency-Key para o anexo."})
    expected_version = _required_version(if_match)
    file_content = await _read_limited_upload_body(
        request,
        content_length=content_length,
        max_bytes=service.max_upload_bytes,
    )
    try:
        file_reference = service.attach_file_for_student(
            current_account,
            metadata_id=metadata_id,
            original_filename=x_sgi_filename,
            content=file_content,
            content_type=content_type,
            expected_version=expected_version,
            idempotency_key=idempotency_key,
        )
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidCertificateMetadataError as exc:
        status_code = 403 if "Apenas contas de aluno" in str(exc) else 404
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except (CertificateFileAlreadyAttachedError, CertificateCollectionLimitError) as exc:
        raise HTTPException(status_code=409, detail={"code": "COLLECTION_LIMIT_REACHED", "message": str(exc)}) from exc
    except CertificateIdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail={"code": "IDEMPOTENCY_KEY_REUSED", "message": str(exc)}) from exc
    except CertificateDraftStateError as exc:
        raise HTTPException(status_code=409, detail={"code": "DRAFT_STATE_DENIED", "message": str(exc)}) from exc
    except CertificateVersionConflictError as exc:
        raise HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": str(exc)}) from exc
    except InvalidCertificateFileError as exc:
        status = 413 if "tamanho máximo" in str(exc) else 400
        code = "FILE_TOO_LARGE" if status == 413 else "INVALID_FILE"
        raise HTTPException(status_code=status, detail={"code": code, "message": str(exc)}) from exc
    except (
        CertificateEvidenceUnavailableError,
        CertificateEvidenceConsistencyError,
    ) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if file_reference.draft_version is None:
        raise HTTPException(status_code=500, detail="A versão da coleção não foi disponibilizada.")
    response.headers["ETag"] = _etag(file_reference.draft_version)
    if file_reference.idempotent_replay:
        response.status_code = 200
    return _certificate_file_upload_response(file_reference)


@router.post(
    "/certificate-metadata/{metadata_id}/submit",
    response_model=CertificateSubmissionResponse,
)
def submit_certificate(
    metadata_id: str,
    response: Response,
    payload: CertificateSubmissionRequest | None = Body(default=None),
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: CertificateMetadataService = Depends(get_certificate_metadata_service),
) -> CertificateSubmissionResponse:
    try:
        certificate = service.submit_certificate_for_student(
            current_account,
            metadata_id=metadata_id,
            expected_version=_required_version(if_match),
            document_date=payload.document_date if payload else None,
            late_justification=payload.late_justification if payload else None,
        )
    except StudentCertificateAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CertificateAlreadySubmittedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CertificateVersionConflictError as exc:
        raise HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": str(exc)}) from exc
    except (CertificateSubmissionError, AcademicConfigurationError) as exc:
        status_code = 403 if "Apenas contas de aluno" in str(exc) else 400
        if "não encontrados para este aluno" in str(exc):
            status_code = 404
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except InvalidCertificateMetadataError as exc:
        status_code = 403 if "Apenas contas de aluno" in str(exc) else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except (
        CertificateEvidenceUnavailableError,
        CertificateEvidenceConsistencyError,
    ) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if certificate.version is None:
        raise HTTPException(status_code=500, detail="A versão resultante da submissão não foi disponibilizada.")
    response.headers["ETag"] = _etag(certificate.version)
    return _certificate_submission_response(certificate)


async def _read_limited_upload_body(
    request: Request, *, content_length: str | None, max_bytes: int
) -> bytes:
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            declared_length = None
        if declared_length is not None and declared_length > max_bytes:
            raise HTTPException(
                status_code=413,
                detail={"code": "FILE_TOO_LARGE", "message": "O arquivo comprobatório excede o tamanho máximo permitido."},
            )
    timeout_seconds = float(
        getattr(request.app.state, "certificate_upload_read_timeout_seconds", 10.0)
    )
    content = bytearray()
    try:
        async with asyncio.timeout(timeout_seconds):
            async for chunk in request.stream():
                content.extend(chunk)
                if len(content) > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail={"code": "FILE_TOO_LARGE", "message": "O arquivo comprobatório excede o tamanho máximo permitido."},
                    )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=408,
            detail={"code": "UPLOAD_TIMEOUT", "message": "O tempo de leitura do arquivo foi excedido."},
        ) from exc
    return bytes(content)


def _grade_option_response(grade: CurriculumGrade) -> CurriculumGradeOptionResponse:
    return CurriculumGradeOptionResponse(
        grade_id=grade.grade_id,
        name=grade.name,
        active=grade.active,
        state_version=grade.version,
        admission_year_start=grade.admission_year_start,
        admission_year_end=grade.admission_year_end,
    )


def _validator_course_response(course: Course) -> ValidatorCourseResponse:
    return ValidatorCourseResponse(
        course_id=course.course_id,
        name=course.name,
        code=course.code,
        active=course.active,
    )


def _validator_course_assignment_response(
    assignment: ValidatorCourseAssignment,
) -> ValidatorCourseAssignmentResponse:
    return ValidatorCourseAssignmentResponse(
        assignment_id=assignment.assignment_id,
        validator_user_id=assignment.user_id,
        course_id=assignment.course_id,
        can_parameterize_rules=assignment.can_parameterize_rules,
        active=assignment.active,
        created_at=assignment.created_at.isoformat(),
        updated_at=assignment.updated_at.isoformat(),
    )


def _catalog_call(operation: Callable[[], T]) -> T:
    try:
        return operation()
    except AcademicCatalogPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AcademicCatalogNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicCatalogConflictError as exc:
        raise HTTPException(
            status_code=412,
            detail={"code": "VERSION_OR_UNIQUENESS_CONFLICT", "message": str(exc)},
        ) from exc
    except AcademicGradeSuccessionUniquenessError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "UNIQUE_CONFLICT", "message": str(exc)},
        ) from exc
    except AcademicGradeSuccessionDomainConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "DOMAIN_CONFLICT", "message": str(exc)},
        ) from exc
    except InvalidAcademicCatalogError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _activity_catalog_call(operation: Callable[[], T]) -> T:
    try:
        return operation()
    except AcademicActivityCatalogPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AcademicActivityCatalogNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicActivityCatalogPreconditionError as exc:
        raise HTTPException(
            status_code=412,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except AcademicActivityCatalogUniquenessError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except AcademicActivityCatalogDomainConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except InvalidAcademicActivityCatalogError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _academic_rule_type_response(definition: AcademicRuleDefinition) -> AcademicRuleTypeResponse:
    return AcademicRuleTypeResponse(
        code=definition.code,
        name=definition.name,
        description=definition.description,
        parameters=[
            AcademicRuleParameterResponse(
                key=parameter.key,
                label=parameter.label,
                description=parameter.description,
                parameter_type=parameter.parameter_type,
                required=parameter.required,
                minimum=parameter.minimum,
                maximum=parameter.maximum,
            )
            for parameter in definition.parameters
        ],
        allows_multiple=definition.allows_multiple,
    )


def _academic_activity_taxonomy_response(
    taxonomy: AcademicActivityTaxonomy,
) -> AcademicActivityTaxonomyResponse:
    return AcademicActivityTaxonomyResponse(
        taxonomy_id=taxonomy.taxonomy_id,
        parent_taxonomy_id=taxonomy.parent_taxonomy_id,
        name=taxonomy.name,
        active=taxonomy.active,
    )


def _rule_version_call(operation: Callable[[], T]) -> T:
    try:
        return operation()
    except AcademicRuleVersionPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AcademicRuleVersionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AcademicRuleVersionConflictError as exc:
        raise HTTPException(
            status_code=412,
            detail={"code": "RULE_VERSION_CONFLICT", "message": str(exc)},
        ) from exc
    except InvalidAcademicRuleVersionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _admin_course_response(course: Course) -> AdminCourseResponse:
    return AdminCourseResponse(
        course_id=course.course_id,
        name=course.name,
        code=course.code,
        active=course.active,
        administrative_status=course.administrative_status,
        version=course.version,
        created_by=course.created_by,
        updated_by=course.updated_by,
        created_at=course.created_at.isoformat() if course.created_at else None,
        updated_at=course.updated_at.isoformat() if course.updated_at else None,
    )


def _admin_grade_response(grade: CurriculumGrade) -> AdminGradeResponse:
    return AdminGradeResponse(
        grade_id=grade.grade_id,
        course_id=grade.course_id,
        name=grade.name,
        active=grade.active,
        admission_year_start=grade.admission_year_start,
        admission_year_end=grade.admission_year_end,
        administrative_status=grade.administrative_status,
        version=grade.version,
        state_version=grade.version,
        created_by=grade.created_by,
        updated_by=grade.updated_by,
        created_at=grade.created_at.isoformat() if grade.created_at else None,
        updated_at=grade.updated_at.isoformat() if grade.updated_at else None,
    )


def _admin_subcategory_response(
    subcategory: ActivitySubcategory,
) -> AdminSubcategoryResponse:
    return AdminSubcategoryResponse(
        subcategory_id=subcategory.subcategory_id,
        course_id=subcategory.course_id,
        grade_id=subcategory.grade_id,
        category_id=subcategory.category_id,
        name=subcategory.name,
        description=subcategory.description,
        active=subcategory.active,
        administrative_status=subcategory.administrative_status,
        version=subcategory.version,
    )


def _admin_category_response(category: ActivityCategory) -> AdminCategoryResponse:
    return AdminCategoryResponse(
        category_id=category.category_id,
        course_id=category.course_id,
        grade_id=category.grade_id,
        name=category.name,
        nature=category.nature,
        description=category.description,
        active=category.active,
        requires_manual_review=category.requires_manual_review,
        administrative_status=category.administrative_status,
        version=category.version,
        subcategories=[
            _admin_subcategory_response(item) for item in category.subcategories
        ],
    )


def _admin_rule_response(rule: CurricularRule) -> AdminRuleResponse:
    return AdminRuleResponse(
        rule_id=rule.rule_id,
        course_id=rule.course_id,
        grade_id=rule.grade_id,
        category_id=rule.category_id,
        subcategory_id=rule.subtype,
        nature=rule.nature,
        limit_type=rule.limit_type,
        limit_value=rule.limit_hours,
        limit_unit=rule.limit_unit,
        admission_year_start=rule.admission_year_start,
        admission_year_end=rule.admission_year_end,
        effective_from=rule.effective_from.isoformat() if rule.effective_from else None,
        effective_to=rule.effective_to.isoformat() if rule.effective_to else None,
        requires_formal_proof=rule.requires_formal_proof,
        requires_manual_review=rule.requires_manual_review,
        allows_unlisted=rule.allows_unlisted,
        active=rule.active,
        administrative_status=rule.administrative_status,
        version=rule.version,
    )


def _admin_grade_succession_response(item) -> AdminGradeSuccessionResponse:
    return AdminGradeSuccessionResponse(
        succession_id=item.succession_id,
        course_id=item.course_id,
        source_grade_id=item.source_grade_id,
        source_grade_name=item.source_grade_name,
        target_grade_id=item.target_grade_id,
        target_grade_name=item.target_grade_name,
        effective_from=item.effective_from.isoformat(),
        effective_to=item.effective_to.isoformat() if item.effective_to else None,
        source_reference=item.source_reference,
        active=item.active,
        created_at=item.created_at.isoformat(),
        state=item.state,
        state_version=item.state_version,
        approved_by=item.approved_by,
        approved_at=item.approved_at.isoformat() if item.approved_at else None,
    )


def _validator_grade_succession_response(
    item,
    actor: UserAccount,
    service: AcademicCatalogService,
) -> AdminGradeSuccessionResponse:
    response = _admin_grade_succession_response(item)
    return response.model_copy(
        update={
            "can_activate": service.can_activate_grade_succession(
                actor,
                course_id=item.course_id,
            )
        }
    )


def _grade_succession_event_response(
    event: CurriculumGradeSuccessionEvent,
) -> GradeSuccessionEventResponse:
    return GradeSuccessionEventResponse(
        event_id=event.event_id,
        succession_id=event.succession_id,
        course_id=event.course_id,
        source_grade_id=event.source_grade_id,
        target_grade_id=event.target_grade_id,
        event_type=event.event_type,
        previous_state=event.previous_state,
        new_state=event.new_state,
        snapshot=event.snapshot,
        actor_user_id=event.actor_user_id,
        state_version=event.state_version,
        occurred_at=event.occurred_at.isoformat(),
    )


def _activity_version_command(
    payload: AcademicActivityVersionRequest,
) -> AcademicActivityVersionCommand:
    return AcademicActivityVersionCommand(
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        items=tuple(
            AcademicActivityItemCommand(
                name=item.name,
                description=item.description,
                taxonomy_id=item.taxonomy_id,
                rules=tuple(
                    AcademicActivityRuleCommand(
                        rule_kind=rule.rule_kind,
                        rule_content=rule.rule_content,
                    )
                    for rule in item.rules
                ),
            )
            for item in payload.items
        ),
        global_rules=tuple(
            AcademicActivityGlobalRuleCommand(
                rule_kind=rule.rule_kind,
                rule_content=rule.rule_content,
            )
            for rule in payload.global_rules
        ),
    )


def _academic_activity_response(activity: AcademicActivity) -> AcademicActivityResponse:
    return AcademicActivityResponse(
        activity_id=activity.activity_id,
        course_id=activity.course_id,
        grade_id=activity.grade_id,
        name=activity.name,
        description=activity.description,
        required_hours=activity.required_hours,
        state=activity.state,
        version=activity.version,
        created_by=activity.created_by,
        created_at=activity.created_at.isoformat(),
        approved_by=activity.approved_by,
        approved_at=activity.approved_at.isoformat() if activity.approved_at else None,
    )


def _academic_activity_version_response(
    version: AcademicActivityVersion,
) -> AcademicActivityVersionResponse:
    return AcademicActivityVersionResponse(
        activity_version_id=version.activity_version_id,
        activity_id=version.activity_id,
        version_number=version.version_number,
        status=version.status,
        checksum=version.checksum,
        canonical_content=version.canonical_content,
        effective_from=version.effective_from.isoformat(),
        effective_to=version.effective_to.isoformat() if version.effective_to else None,
        authored_by=version.authored_by,
        authored_at=version.authored_at.isoformat(),
        state_version=version.state_version,
    )


def _academic_activity_catalog_response(
    catalog: AcademicActivityCatalog,
) -> AcademicActivityCatalogResponse:
    return AcademicActivityCatalogResponse(
        activity=_academic_activity_response(catalog.activity),
        version=(
            _academic_activity_version_response(catalog.version)
            if catalog.version is not None
            else None
        ),
        items=[
            AcademicActivityItemResponse(
                item_id=item.item_id,
                activity_version_id=item.activity_version_id,
                taxonomy_id=item.taxonomy_id,
                name=item.name,
                description=item.description,
                rules=[
                    AcademicActivityRuleResponse(
                        activity_rule_id=rule.activity_rule_id,
                        item_id=rule.item_id,
                        rule_kind=rule.rule_kind,
                        rule_content=rule.rule_content,
                    )
                    for rule in item.rules
                ],
            )
            for item in catalog.items
        ],
        global_rules=[
            AcademicActivityGlobalRuleResponse(
                global_rule_id=rule.global_rule_id,
                activity_version_id=rule.activity_version_id,
                rule_kind=rule.rule_kind,
                rule_content=rule.rule_content,
            )
            for rule in catalog.global_rules
        ],
    )


def _admin_requirement_response(
    requirement: CurricularRequirement,
) -> AdminRequirementResponse:
    return AdminRequirementResponse(
        requirement_id=requirement.requirement_id,
        grade_id=requirement.grade_id,
        nature=requirement.nature,
        required_hours=requirement.required_hours,
        mandatory=requirement.mandatory,
        active=requirement.active,
    )


def _academic_rule_version_response(
    version: AcademicRuleVersion,
) -> AcademicRuleVersionResponse:
    return AcademicRuleVersionResponse(
        rule_version_id=version.rule_version_id,
        course_id=version.course_id,
        grade_id=version.grade_id,
        version_number=version.version_number,
        checksum=version.checksum,
        canonical_content=version.canonical_content,
        effective_from=version.effective_from.isoformat(),
        effective_to=version.effective_to.isoformat() if version.effective_to else None,
        status=version.status,
        state_version=version.state_version,
        approved_by=version.approved_by,
        approved_at=version.approved_at.isoformat() if version.approved_at else None,
        activated_by=version.activated_by,
        activated_at=version.activated_at.isoformat() if version.activated_at else None,
        superseded_at=version.superseded_at.isoformat() if version.superseded_at else None,
    )


def _admin_history_response(
    entry: AcademicCatalogHistoryEntry,
) -> AdminCatalogHistoryResponse:
    return AdminCatalogHistoryResponse(
        history_id=entry.history_id,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        course_id=entry.course_id,
        grade_id=entry.grade_id,
        action=entry.action,
        version=entry.version,
        actor_user_id=entry.actor_user_id,
        occurred_at=entry.occurred_at.isoformat(),
        before_state=entry.before_state,
        after_state=entry.after_state,
    )


def _profile_response(
    profile: AcademicProfile,
    service: AcademicProfileService,
) -> AcademicProfileResponse:
    course = service.get_course(profile.course_id)
    grade = service.get_curriculum_grade(profile.grade_id)
    if course is None or grade is None:
        raise HTTPException(
            status_code=500,
            detail="Perfil acadêmico sem referência consistente de curso ou grade.",
        )
    return AcademicProfileResponse(
        profile_id=profile.profile_id,
        course_id=profile.course_id,
        course_name=course.name,
        grade_id=profile.grade_id,
        grade_name=grade.name,
        enrollment=profile.enrollment,
        current_period=profile.current_period,
        academic_status=profile.academic_status,
        admission_year=profile.admission_year,
        created_at=profile.created_at.isoformat(),
        updated_at=profile.updated_at.isoformat(),
    )


def _academic_binding_response(binding: AcademicBinding) -> AcademicBindingResponse:
    return AcademicBindingResponse(
        binding_id=binding.binding_id,
        enrollment_raw=binding.enrollment_raw,
        status=binding.status,
        derivation_status=binding.derivation_status.value,
        derivation_rule=binding.derivation_rule,
        derived_data=binding.derived_data,
        course_id=binding.course_id,
        initial_grade_id=binding.initial_grade_id,
        current_grade_id=binding.current_grade_id,
        confirmed_by=binding.confirmed_by,
        confirmed_at=binding.confirmed_at.isoformat() if binding.confirmed_at else None,
        rejection_reason=binding.rejection_reason,
        state_version=binding.state_version,
        created_at=binding.created_at.isoformat(),
        updated_at=binding.updated_at.isoformat(),
    )


def _curriculum_migration_response(
    request: CurriculumMigrationRequest,
) -> CurriculumMigrationResponse:
    return CurriculumMigrationResponse(
        request_id=request.request_id,
        binding_id=request.binding_id,
        course_id=request.course_id,
        source_grade_id=request.source_grade_id,
        target_grade_id=request.target_grade_id,
        state=request.state,
        justification=request.justification,
        student_complement=request.student_complement,
        requested_at=request.requested_at.isoformat(),
        decided_by=request.decided_by,
        decided_at=request.decided_at.isoformat() if request.decided_at else None,
        decision_justification=request.decision_justification,
        state_version=request.state_version,
        created_at=request.created_at.isoformat(),
        updated_at=request.updated_at.isoformat(),
    )


def _curricular_context_response(
    context: StudentCurricularContext,
) -> CurricularContextResponse:
    progress = [_curricular_progress_response(item) for item in context.progress]
    ac_item = _find_progress(progress, "AC")
    return CurricularContextResponse(
        status=context.status,
        course_id=context.course.course_id if context.course else None,
        course_name=context.course.name if context.course else None,
        grade_id=context.grade.grade_id if context.grade else None,
        grade_name=context.grade.name if context.grade else None,
        admission_year=context.admission_year,
        current_period=context.current_period,
        academic_status=context.academic_status,
        requires_ac=ac_item is not None and ac_item.mandatory,
        ac_required_hours=ac_item.required_hours if ac_item else 0,
        ac_computed_hours=ac_item.computed_hours if ac_item else 0,
        ac_missing_hours=ac_item.missing_hours if ac_item else 0,
        progress=progress,
    )


def _curricular_progress_response(
    item: CurricularProgress,
) -> CurricularProgressResponse:
    return CurricularProgressResponse(
        nature=item.nature.value,
        required_hours=item.required_hours,
        computed_hours=item.computed_hours,
        missing_hours=item.missing_hours,
        mandatory=item.mandatory,
    )


def _find_progress(
    progress: list[CurricularProgressResponse],
    nature: str,
) -> CurricularProgressResponse | None:
    return next((item for item in progress if item.nature == nature), None)


def _student_dashboard_summary_response(
    summary: StudentDashboardSummary,
) -> StudentDashboardSummaryResponse:
    totals = [_student_dashboard_hours_response(item) for item in summary.totals]
    return StudentDashboardSummaryResponse(
        status=summary.status,
        course_id=summary.course.course_id if summary.course else None,
        course_name=summary.course.name if summary.course else None,
        grade_id=summary.grade.grade_id if summary.grade else None,
        grade_name=summary.grade.name if summary.grade else None,
        admission_year=summary.admission_year,
        current_period=summary.current_period,
        academic_status=summary.academic_status,
        requires_ac=_has_mandatory_total(totals, "AC"),
        totals=totals,
    )


def _student_dashboard_hours_response(
    item: StudentDashboardHours,
) -> StudentDashboardHoursResponse:
    return StudentDashboardHoursResponse(
        nature=item.nature.value,
        required_hours=item.required_hours,
        declared_hours=item.declared_hours,
        approved_hours=item.approved_hours,
        awaiting_confirmation_hours=item.awaiting_confirmation_hours,
        confirmed_hours=item.confirmed_hours,
        refused_hours=item.refused_hours,
        missing_hours=item.missing_hours,
        recognized_type_count=item.recognized_type_count,
        diversity_satisfied=item.diversity_satisfied,
        requirement_satisfied=item.requirement_satisfied,
        mandatory=item.mandatory,
        breakdown=[
            _student_dashboard_hour_breakdown_response(breakdown)
            for breakdown in item.breakdown
        ],
    )


def _student_dashboard_hour_breakdown_response(
    item: StudentDashboardHourBreakdown,
) -> StudentDashboardHourBreakdownResponse:
    return StudentDashboardHourBreakdownResponse(
        key=item.key,
        label=item.label,
        hours=item.hours,
        description=item.description,
    )


def _has_mandatory_total(
    totals: list[StudentDashboardHoursResponse],
    nature: str,
) -> bool:
    return any(item.nature == nature and item.mandatory for item in totals)


def _certificate_metadata_options_response(
    options: CertificateMetadataOptions,
) -> CertificateMetadataOptionsResponse:
    return CertificateMetadataOptionsResponse(
        status=options.status,
        course_id=options.course.course_id if options.course else None,
        course_name=options.course.name if options.course else None,
        grade_id=options.grade.grade_id if options.grade else None,
        grade_name=options.grade.name if options.grade else None,
        categories=[
            _certificate_metadata_category_response(category)
            for category in options.categories
        ],
    )


def _certificate_metadata_category_response(
    category: CertificateMetadataCategoryOption,
) -> CertificateMetadataCategoryResponse:
    return CertificateMetadataCategoryResponse(
        category_id=category.category_id,
        name=category.name,
        nature=category.nature,
        requires_subtype=category.requires_subtype,
        subtypes=list(category.subtypes),
        subtype_options=[
            CertificateMetadataSubtypeOptionResponse(
                subtype_id=option.subtype_id,
                name=option.name,
            )
            for option in category.subtype_options
        ],
        description=category.description,
        rule_text=category.rule_text,
        calculation_unit=category.calculation_unit,
        hours_per_unit=category.hours_per_unit,
        semester_limit=category.semester_limit,
        requires_unit_count=category.requires_unit_count,
        manual_review=category.manual_review,
    )


def _certificate_metadata_response(
    draft: CertificateMetadataDraft,
) -> CertificateMetadataResponse:
    return CertificateMetadataResponse(
        metadata_id=draft.metadata_id,
        course_id=draft.course_id,
        grade_id=draft.grade_id,
        category_id=draft.category_id,
        category_nature=draft.category_nature,
        subtype=draft.subtype,
        activity_title=draft.activity_title,
        declared_hours=draft.declared_hours,
        realization_month=draft.realization_month,
        realization_year=draft.realization_year,
        reference_semester=draft.reference_semester,
        responsible_institution=draft.responsible_institution,
        proof_type=draft.proof_type,
        unit_count=draft.unit_count,
        potential_hours=draft.potential_hours,
        potential_rule=draft.potential_rule,
        status=draft.status.value,
        created_at=draft.created_at.isoformat(),
        updated_at=draft.updated_at.isoformat(),
        version=draft.version,
        lifecycle_status=draft.lifecycle_status.value if draft.lifecycle_status else None,
        project_condition=(draft.project_condition.value if draft.project_condition else None),
        project_name=draft.project_name,
        scholarship_condition=(draft.scholarship_condition.value if draft.scholarship_condition else None),
    )


def _etag(version: int | None) -> str:
    return f'"{version}"' if version is not None else '"legacy"'


def _required_version(value: str | None) -> int:
    if value is None:
        raise HTTPException(status_code=428, detail={"code": "PRECONDITION_REQUIRED", "message": "Informe If-Match com a versão do rascunho."})
    normalized = value.strip().strip('"')
    if not normalized.isdigit() or int(normalized) < 1:
        raise HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": "A versão informada é inválida."})
    return int(normalized)


def _required_admin_version(value: str | None) -> int:
    if value is None:
        raise HTTPException(
            status_code=428,
            detail={
                "code": "PRECONDITION_REQUIRED",
                "message": "Informe If-Match com a versão administrativa.",
            },
        )
    normalized = value.strip().strip('"')
    if not normalized.isdigit() or int(normalized) < 1:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_VERSION", "message": "If-Match inválido."},
        )
    return int(normalized)


def _certificate_file_upload_response(
    file_reference: CertificateFileReference,
) -> CertificateFileUploadResponse:
    return CertificateFileUploadResponse(
        file_id=file_reference.file_id,
        metadata_id=file_reference.metadata_id,
        original_filename=file_reference.original_filename,
        extension=file_reference.extension,
        size_bytes=file_reference.size_bytes,
        mime_type=file_reference.mime_type,
        uploaded_at=file_reference.uploaded_at.isoformat(),
        position=file_reference.draft_position or 1,
    )


def _certificate_evidence_file_response(file_reference) -> CertificateEvidenceFileResponse:
    return CertificateEvidenceFileResponse(
        file_id=file_reference.file_id,
        position=file_reference.position if hasattr(file_reference, "position") else (file_reference.draft_position or 1),
        original_filename=file_reference.original_filename,
        extension=file_reference.extension,
        size_bytes=file_reference.size_bytes,
        mime_type=file_reference.mime_type,
        uploaded_at=file_reference.uploaded_at.isoformat(),
    )


def _certificate_submission_response(
    certificate: SubmittedCertificate,
) -> CertificateSubmissionResponse:
    if (
        certificate.academic_rule_version_id is None
        or certificate.academic_rule_checksum is None
        or certificate.academic_calculation_snapshot is None
    ):
        raise HTTPException(
            status_code=500,
            detail="A submissão não disponibilizou o vínculo completo da regra aplicada.",
        )
    if (
        certificate.revision_id is None
        or certificate.project_condition is None
        or certificate.scholarship_condition is None
    ):
        raise HTTPException(status_code=500, detail="A revisão confirmada está incompleta.")
    return CertificateSubmissionResponse(
        certificate_id=certificate.certificate_id,
        metadata_id=certificate.metadata_id,
        file_id=certificate.file_id,
        course_id=certificate.course_id,
        grade_id=certificate.grade_id,
        docente_status=certificate.docente_status.value,
        institutional_status=certificate.institutional_status.value,
        submitted_at=certificate.submitted_at.isoformat(),
        academic_rule_version_id=certificate.academic_rule_version_id,
        academic_rule_checksum=certificate.academic_rule_checksum,
        academic_calculation_snapshot=certificate.academic_calculation_snapshot,
        document_date=certificate.document_date,
        deadline_date=certificate.deadline_date,
        submitted_outside_deadline=certificate.submitted_outside_deadline,
        message=(
            "Envio recebido pelo SGI. O certificado ficará disponível para análise "
            "docente, sem confirmação automática no IdUFF."
        ),
        revision_id=certificate.revision_id,
        revision_number=certificate.revision_number,
        project_condition=certificate.project_condition.value,
        project_name=certificate.project_name,
        scholarship_condition=certificate.scholarship_condition.value,
    )


def _submitted_certificate_summary_response(
    certificate: SubmittedCertificateSummary,
) -> SubmittedCertificateSummaryResponse:
    return SubmittedCertificateSummaryResponse(
        certificate_id=certificate.certificate_id,
        category_id=certificate.category_id,
        category_nature=certificate.category_nature,
        subtype=certificate.subtype,
        activity_title=certificate.activity_title,
        declared_hours=certificate.declared_hours,
        realization_month=certificate.realization_month,
        realization_year=certificate.realization_year,
        reference_semester=certificate.reference_semester,
        responsible_institution=certificate.responsible_institution,
        proof_type=certificate.proof_type,
        original_filename=certificate.original_filename,
        docente_status=certificate.docente_status.value,
        institutional_status=certificate.institutional_status.value,
        submitted_at=certificate.submitted_at.isoformat(),
        withdrawn_at=certificate.withdrawn_at.isoformat() if certificate.withdrawn_at else None,
        revision_id=certificate.revision_id,
        revision_number=certificate.revision_number,
        project_condition=(certificate.project_condition.value if certificate.project_condition else None),
        project_name=certificate.project_name,
        scholarship_condition=(certificate.scholarship_condition.value if certificate.scholarship_condition else None),
        files=[_certificate_evidence_file_response(item) for item in certificate.files],
    )


def _validator_queue_certificate_response(
    certificate: ValidatorQueueCertificateSummary,
) -> ValidatorQueueCertificateResponse:
    return ValidatorQueueCertificateResponse(
        certificate_id=certificate.certificate_id,
        category_id=certificate.category_id,
        student_name=certificate.student_name,
        student_enrollment=certificate.student_enrollment,
        course_name=certificate.course_name,
        course_code=certificate.course_code,
        grade_name=certificate.grade_name,
        category_nature=certificate.category_nature,
        subtype=certificate.subtype,
        activity_title=certificate.activity_title,
        declared_hours=certificate.declared_hours,
        realization_month=certificate.realization_month,
        realization_year=certificate.realization_year,
        reference_semester=certificate.reference_semester,
        docente_status=certificate.docente_status.value,
        institutional_status=certificate.institutional_status.value,
        submitted_at=certificate.submitted_at.isoformat(),
        revision_id=certificate.revision_id,
        revision_number=certificate.revision_number,
    )


def _duplicate_assessment_response(row: dict[str, object]) -> dict[str, object]:
    decided_at = row["decided_at"]
    if isinstance(decided_at, datetime):
        decided_at_value = decided_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    else:
        decided_at_value = str(decided_at)
    outcome = str(row["outcome"])
    return {
        "assessment_id": str(row["assessment_id"]),
        "certificate_id": str(row["certificate_id"]),
        "revision_id": str(row["revision_id"]),
        "outcome": outcome,
        "candidate": {"certificate_id": str(row["candidate_certificate_id"]), "revision_id": str(row["candidate_revision_id"])},
        "original": {"certificate_id": str(row["original_certificate_id"]), "revision_id": str(row["original_revision_id"])} if row.get("original_certificate_id") else None,
        "justification": str(row["justification"]),
        "author": {"user_id": str(row["author_user_id"]), "name": str(row["author_name"])},
        "decided_at": decided_at_value,
        "evidence": {"snapshot_id": str(row["snapshot_id"]), "snapshot_digest_sha256": str(row["evidence_digest_sha256"]), "comparison_correlation_id": str(row["correlation_id"])},
        "docente_status": str(row["docente_status"]),
        "institutional_status": str(row["institutional_status"]),
        "homologated_hours": int(row["homologated_hours"]),
    }


def _validator_certificate_detail_response(
    certificate: ValidatorCertificateDetail,
    *,
    duplicate_assessment: dict[str, object] | None = None,
    duplicate_assessment_history: list[dict[str, object]] | None = None,
    legacy_duplicate_without_assessment: bool = False,
) -> ValidatorCertificateDetailResponse:
    return ValidatorCertificateDetailResponse(
        certificate_id=certificate.certificate_id,
        student_name=certificate.student_name,
        student_enrollment=certificate.student_enrollment,
        course_name=certificate.course_name,
        course_code=certificate.course_code,
        grade_name=certificate.grade_name,
        category_nature=certificate.category_nature,
        subtype=certificate.subtype,
        proposed_category_id=certificate.proposed_category_id,
        proposed_subtype=certificate.proposed_subtype,
        final_category_id=certificate.final_category_id,
        final_subtype=certificate.final_subtype,
        unit_count=certificate.unit_count,
        potential_hours=certificate.potential_hours,
        potential_rule=certificate.potential_rule,
        maximum_allowed_hours=certificate.maximum_allowed_hours,
        final_category_options=[
            _certificate_metadata_category_response(option)
            for option in certificate.final_category_options
        ],
        activity_title=certificate.activity_title,
        declared_hours=certificate.declared_hours,
        realization_month=certificate.realization_month,
        realization_year=certificate.realization_year,
        reference_semester=certificate.reference_semester,
        responsible_institution=certificate.responsible_institution,
        proof_type=certificate.proof_type,
        original_filename=certificate.original_filename,
        file_extension=certificate.file_extension,
        file_size_bytes=certificate.file_size_bytes,
        file_mime_type=certificate.file_mime_type,
        file_uploaded_at=certificate.file_uploaded_at.isoformat(),
        file_available=certificate.file_available,
        docente_status=certificate.docente_status.value,
        institutional_status=certificate.institutional_status.value,
        homologated_hours=certificate.homologated_hours,
        decision_justification=certificate.decision_justification,
        decision_author_name=certificate.decision_author_name,
        decided_at=certificate.decided_at.isoformat()
        if certificate.decided_at is not None
        else None,
        decision_history=[
            ValidatorCertificateDecisionHistoryResponse(
                status_type=history.status_type,
                previous_value=history.previous_value.value
                if history.previous_value is not None
                else None,
                new_value=history.new_value.value,
                responsible_name=history.responsible_name,
                reason=history.reason,
                changed_at=history.changed_at.isoformat(),
                homologated_hours=history.homologated_hours,
                final_category_id=history.final_category_id,
                final_subtype=history.final_subtype,
                revision_id=history.revision_id,
            )
            for history in certificate.decision_history
        ],
        institutional_forwarding=(
            ValidatorInstitutionalForwardingResponse(
                protocol_reference=(
                    certificate.institutional_forwarding.protocol_reference
                ),
                forwarded_at=(
                    certificate.institutional_forwarding.forwarded_at.isoformat()
                ),
                registered_at=(
                    certificate.institutional_forwarding.registered_at.isoformat()
                ),
                responsible_name=(
                    certificate.institutional_forwarding.responsible_name
                ),
            )
            if certificate.institutional_forwarding is not None
            else None
        ),
        submitted_at=certificate.submitted_at.isoformat(),
        revision_id=certificate.revision_id,
        revision_number=certificate.revision_number,
        project_condition=(certificate.project_condition.value if certificate.project_condition else None),
        project_name=certificate.project_name,
        scholarship_condition=(certificate.scholarship_condition.value if certificate.scholarship_condition else None),
        files=[_certificate_evidence_file_response(item) for item in certificate.files],
        duplicate_assessment=duplicate_assessment,
        duplicate_assessment_history=duplicate_assessment_history or [],
        legacy_duplicate_without_assessment=legacy_duplicate_without_assessment,
    )


def _administrative_certificate_detail_response(
    certificate: ValidatorCertificateDetail,
) -> AdministrativeCertificateDetailResponse:
    validator_payload = _validator_certificate_detail_response(certificate)
    return AdministrativeCertificateDetailResponse(
        **validator_payload.model_dump(
            exclude={
                "final_category_options",
                "revision_id",
                "revision_number",
                "files",
                "duplicate_assessment",
                "duplicate_assessment_history",
                "legacy_duplicate_without_assessment",
            }
        )
    )


def _validator_certificate_file_response(
    certificate_file: ValidatorCertificateFile,
) -> Response:
    encoded_filename = quote(certificate_file.original_filename, safe="")
    return Response(
        content=certificate_file.content,
        media_type=certificate_file.mime_type,
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
            "Content-Length": str(certificate_file.size_bytes),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _notification_event_response(
    event: NotificationEvent,
) -> NotificationEventResponse:
    return NotificationEventResponse(
        notification_id=event.notification_id,
        event_type=event.event_type,
        title=event.title,
        message=event.message,
        related_entity_type=event.related_entity_type,
        related_entity_id=event.related_entity_id,
        created_at=event.created_at.isoformat(),
        recipient_user_id=event.recipient_user_id,
        channel=event.channel.value,
        event_reason=event.event_reason,
        academic_state=event.academic_state,
        operational_state=event.operational_state,
        revision_id=event.revision_id,
        course_id=event.course_id,
    )


def _validator_institutional_context_response(
    certificate: ValidatorCertificateDetail,
) -> ValidatorInstitutionalContextResponse:
    forwarding = certificate.institutional_forwarding
    return ValidatorInstitutionalContextResponse(
        certificate_id=certificate.certificate_id,
        institutional_status=certificate.institutional_status.value,
        institutional_forwarding=(
            ValidatorInstitutionalForwardingResponse(
                protocol_reference=forwarding.protocol_reference,
                forwarded_at=forwarding.forwarded_at.isoformat(),
                registered_at=forwarding.registered_at.isoformat(),
                responsible_name=forwarding.responsible_name,
            )
            if forwarding is not None
            else None
        ),
        can_register_forwarding=(
            certificate.institutional_forwarding is None
            and certificate.docente_status
            in {
                CertificateDocenteStatus.VALIDADO,
                CertificateDocenteStatus.VALIDADO_PARCIAL,
            }
        ),
    )


def _certificate_revision_response(
    revision: CertificateRevision,
) -> CertificateRevisionResponse:
    return CertificateRevisionResponse(
        revision_id=revision.revision_id,
        certificate_id=revision.certificate_id,
        revision_number=revision.revision_number,
        author_user_id=revision.author_user_id,
        submitted_at=revision.submitted_at.isoformat(),
        file_id=revision.file_id,
        original_filename=revision.original_filename,
        activity_title=revision.activity_title,
        category_id=revision.category_id,
        category_nature=revision.category_nature,
        subtype=revision.subtype,
        declared_hours=revision.declared_hours,
        realization_month=revision.realization_month,
        realization_year=revision.realization_year,
        reference_semester=revision.reference_semester,
        responsible_institution=revision.responsible_institution,
        proof_type=revision.proof_type,
        project_condition=revision.project_condition.value,
        project_name=revision.project_name,
        scholarship_condition=revision.scholarship_condition.value,
        academic_rule_version_id=revision.academic_rule_version_id,
        academic_rule_checksum=revision.academic_rule_checksum,
        academic_calculation_snapshot=revision.academic_calculation_snapshot,
        is_current=revision.is_current,
        files=[_certificate_evidence_file_response(item) for item in revision.files],
    )


def _academic_timeline_entry_response(
    entry: AcademicTimelineEntry,
) -> AcademicTimelineEntryResponse:
    return AcademicTimelineEntryResponse(
        event_id=entry.event_id,
        certificate_id=entry.certificate_id,
        revision_id=entry.revision_id,
        axis=entry.axis.value,
        previous_state=entry.previous_state,
        new_state=entry.new_state,
        author_user_id=entry.author_user_id,
        author_name=entry.author_name,
        reason=entry.reason,
        occurred_at=entry.occurred_at.isoformat(),
    )
