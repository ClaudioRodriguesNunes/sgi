from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
import hashlib
from typing import Protocol
from uuid import uuid4

from backend.app.domain.academic import (
    AcademicProfile,
    AcademicRuleVersion,
    AcademicRuleVersionStatus,
    ActivityCategory,
    Course,
    CurricularProgressStatus,
    CurricularRequirement,
    CurricularRequirementNature,
    CurricularRule,
    CurricularRuleLimitType,
    CurricularRuleLimitUnit,
    CurriculumGrade,
    SubmissionDeadlinePolicy,
    ValidatorCourseAssignment,
)
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    decide_authorization,
)
from backend.app.domain.audit import AuditActor, AuditEvent
from backend.app.domain.ac_regulations import (
    AC_ITEMS_BY_CATEGORY,
    calculate_potential_hours,
)
from backend.app.domain.certificates import (
    AcademicTimelineEntry,
    CertificateAlreadySubmittedError,
    CertificateCollectionLimitError,
    CertificateDocenteStatus,
    CertificateFileAlreadyAttachedError,
    CertificateMetadataCategoryOption,
    CertificateMetadataSubtypeOption,
    CertificateMetadataDraft,
    CertificateDraftLifecycle,
    CertificateVersionConflictError,
    CertificateDraftStateError,
    draft_mutation_permissions,
    CertificateMetadataOptions,
    CertificateMetadataStatus,
    CertificateFileReference,
    CertificateIdempotencyConflictError,
    CertificateInstitutionalStatus,
    ProjectCondition,
    ScholarshipCondition,
    CertificateSubmissionError,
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
    ValidatorInstitutionalStatusUpdate,
    ValidatorQueueCertificateSummary,
    ValidatorQueueFilters,
    ALLOWED_CERTIFICATE_FILE_TYPES,
    normalize_required_text,
    normalize_optional_validator_queue_reference_semester,
    normalize_optional_validator_queue_text_filter,
    validate_certificate_file,
    validate_institutional_forwarding,
    validate_institutional_status_update,
    validate_validator_certificate_decision,
    validate_activity_title,
    validate_declared_hours,
    validate_realization_month,
    validate_realization_year,
    validate_reference_semester,
    validate_project_and_scholarship,
)
from backend.app.domain.notifications import (
    NotificationEventType,
    normalize_notification_excerpt,
)
from backend.app.services.notifications import NotificationService
from backend.app.services.operations import (
    InternalNotificationIntent,
    OperationalService,
    PreparedOperationalMessage,
)
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.academic_configuration import assess_submission_deadline
from backend.app.services.evidence_storage import (
    EvidenceIntegrity,
    EvidenceIntegrityError,
    EvidenceNotFoundError,
    EvidenceStorage,
    EvidenceStorageError,
)
from backend.app.services.certificate_ocr import (
    CertificateOcr,
    DisabledCertificateOcr,
    OcrResult,
)


class CertificateMetadataRepository(Protocol):
    def get_academic_profile_by_user_id(
        self,
        user_id: str,
    ) -> AcademicProfile | None: ...

    def get_academic_binding_status_by_user_id(self, user_id: str) -> str | None: ...

    def get_course(self, course_id: str) -> Course | None: ...

    def get_curriculum_grade(self, grade_id: str) -> CurriculumGrade | None: ...

    def list_active_curricular_requirements(
        self,
        grade_id: str,
    ) -> list[CurricularRequirement]: ...

    def list_active_activity_categories(
        self,
        course_id: str,
    ) -> list[ActivityCategory]: ...

    def list_active_curricular_rules(
        self,
        grade_id: str,
        admission_year: int,
    ) -> list[CurricularRule]: ...

    def list_active_validators_for_course(
        self,
        course_id: str,
    ) -> list[ValidatorCourseAssignment]: ...

    def list_active_academic_rule_versions(
        self, course_id: str, grade_id: str, applied_at: datetime
    ) -> list[AcademicRuleVersion]: ...

    def get_submission_deadline_policy(
        self, course_id: str, applied_at: datetime
    ) -> SubmissionDeadlinePolicy | None: ...

    def save_certificate_metadata_draft(
        self,
        draft: CertificateMetadataDraft,
        *,
        audit_event: AuditEvent,
    ) -> CertificateMetadataDraft: ...

    def get_certificate_metadata_draft_for_student(
        self,
        metadata_id: str,
        user_id: str,
    ) -> CertificateMetadataDraft | None: ...

    def get_resumable_certificate_metadata_draft_for_student(
        self,
        user_id: str,
    ) -> CertificateMetadataDraft | None: ...

    def update_certificate_metadata_draft_for_student(
        self, draft: CertificateMetadataDraft, *, expected_version: int, audit_event: AuditEvent
    ) -> CertificateMetadataDraft | None: ...

    def withdraw_certificate_for_student(
        self, metadata_id: str, user_id: str, *, expected_version: int,
        withdrawn_at: datetime, audit_event: AuditEvent
    ) -> CertificateMetadataDraft | None: ...

    def get_certificate_file_reference_by_metadata_id_for_student(
        self,
        metadata_id: str,
        user_id: str,
    ) -> CertificateFileReference | None: ...

    def list_certificate_file_references_for_student(
        self, metadata_id: str, user_id: str
    ) -> list[CertificateFileReference]: ...

    def get_certificate_file_reference_by_idempotency_key_for_student(
        self, metadata_id: str, user_id: str, idempotency_key: str
    ) -> CertificateFileReference | None: ...

    def save_certificate_file_reference(
        self,
        file_reference: CertificateFileReference,
        *,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> CertificateFileReference: ...

    def detach_certificate_file_reference_for_student(
        self, metadata_id: str, file_id: str, user_id: str, *,
        expected_version: int, detached_at: datetime, audit_event: AuditEvent,
    ) -> int | None: ...

    def backfill_certificate_file_integrity(
        self,
        file_id: str,
        *,
        storage_reference: str,
        content_hash_algorithm: str,
        content_hash: str,
    ) -> bool: ...

    def get_submitted_certificate_by_metadata_id_for_student(
        self,
        metadata_id: str,
        user_id: str,
    ) -> SubmittedCertificate | None: ...

    def save_submitted_certificate(
        self,
        certificate: SubmittedCertificate,
        *,
        file_references: tuple[CertificateFileReference, ...],
        expected_version: int,
        audit_event: AuditEvent,
        operational_messages: tuple[
            tuple[object, object],
            ...,
        ] = (),
    ) -> SubmittedCertificate: ...

    def list_submitted_certificates_by_user_id(
        self,
        user_id: str,
    ) -> list[SubmittedCertificateSummary]: ...

    def list_certificate_revisions_for_student(
        self, certificate_id: str, user_id: str
    ) -> list[CertificateRevision]: ...

    def list_certificate_revisions_by_course_ids(
        self, certificate_id: str, course_ids: tuple[str, ...]
    ) -> list[CertificateRevision]: ...

    def get_certificate_revision_file_for_student(
        self, certificate_id: str, revision_id: str, user_id: str,
        file_id: str | None = None,
    ) -> CertificateFileReference | None: ...

    def get_certificate_revision_file_by_course_ids(
        self, certificate_id: str, revision_id: str, course_ids: tuple[str, ...],
        file_id: str | None = None,
    ) -> CertificateFileReference | None: ...

    def list_certificate_timeline_for_student(
        self, certificate_id: str, user_id: str
    ) -> list[AcademicTimelineEntry]: ...

    def list_certificate_timeline_by_course_ids(
        self, certificate_id: str, course_ids: tuple[str, ...], *,
        include_docente: bool, include_institutional: bool,
    ) -> list[AcademicTimelineEntry]: ...

    def list_submitted_certificates_by_course_ids(
        self,
        course_ids: tuple[str, ...],
        *,
        filters: ValidatorQueueFilters,
        limit: int,
    ) -> list[ValidatorQueueCertificateSummary]: ...

    def get_validator_certificate_detail_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
    ) -> ValidatorCertificateDetail | None: ...


    def get_validator_certificate_file_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
        file_id: str | None = None,
    ) -> CertificateFileReference | None: ...

    def update_validator_certificate_decision_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
        *,
        docente_status: CertificateDocenteStatus,
        homologated_hours: int,
        decision_justification: str,
        decision_author_user_id: str,
        final_category_id: str,
        final_subtype: str | None,
        expected_revision_id: str,
        decided_at: datetime,
        audit_event: AuditEvent,
        operational_messages: tuple[
            tuple[object, object],
            ...,
        ] = (),
    ) -> ValidatorCertificateDetail | None: ...

    def register_validator_institutional_forwarding_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
        *,
        protocol_reference: str | None,
        forwarded_at: date,
        responsible_user_id: str,
        registered_at: datetime,
        audit_event: AuditEvent,
        operational_messages: tuple[
            tuple[object, object],
            ...,
        ] = (),
    ) -> ValidatorCertificateDetail | None: ...

    def update_validator_institutional_status_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
        *,
        institutional_status: ValidatorInstitutionalStatusUpdate,
        responsible_user_id: str,
        registered_at: datetime,
        audit_event: AuditEvent,
        operational_messages: tuple[
            tuple[object, object],
            ...,
        ] = (),
    ) -> ValidatorCertificateDetail | None: ...


class CurrentCapabilityRepository(Protocol):
    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]: ...


class CurrentAccountRepository(Protocol):
    def get(self, user_id: str) -> UserAccount | None: ...


@dataclass(frozen=True, slots=True)
class CreateCertificateMetadataCommand:
    activity_title: str
    category_id: str | None
    subtype: str | None
    declared_hours: int
    realization_month: int
    realization_year: int
    reference_semester: str
    responsible_institution: str
    proof_type: str
    unit_count: int | None = None
    project_condition: str | None = None
    project_name: str | None = None
    scholarship_condition: str | None = None


@dataclass(frozen=True, slots=True)
class RegisterInstitutionalForwardingCommand:
    protocol_reference: str | None = None
    forwarded_at: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateInstitutionalStatusCommand:
    status: str


class StudentCertificateAuthorizationError(InvalidCertificateMetadataError):
    """Raised when explicit student capability or ownership is denied."""


class CertificateEvidenceUnavailableError(RuntimeError):
    """Raised when evidence bytes cannot be returned with verified integrity."""


class CertificateEvidenceConsistencyError(RuntimeError):
    """Raised when storage/database compensation cannot reach a known state."""


def select_applicable_academic_rule_version(
    versions: list[AcademicRuleVersion], *, applied_at: datetime
) -> AcademicRuleVersion:
    instant = applied_at.astimezone(UTC)
    applicable = [
        version
        for version in versions
        if version.status is AcademicRuleVersionStatus.ACTIVE
        and version.effective_from <= instant
        and (version.effective_to is None or instant < version.effective_to)
    ]
    if not applicable:
        raise CertificateSubmissionError(
            "Nenhuma versão ativa de regra é aplicável à submissão neste instante."
        )
    if len(applicable) != 1:
        raise CertificateSubmissionError(
            "Mais de uma versão de regra é aplicável; a submissão foi recusada com segurança."
        )
    return applicable[0]


def build_academic_calculation_snapshot(
    *,
    rule_version: AcademicRuleVersion,
    draft: CertificateMetadataDraft,
    profile: AcademicProfile,
    applied_by_user_id: str,
    applied_at: datetime,
) -> dict[str, object]:
    content = rule_version.canonical_content
    course = _snapshot_object(content, "course")
    grade = _snapshot_object(content, "grade")
    validity = _snapshot_object(content, "validity")
    categories = _snapshot_list(content, "categories")
    requirements = _snapshot_list(content, "requirements")
    rules = _snapshot_list(content, "rules")
    if course.get("course_id") != draft.course_id or grade.get("grade_id") != draft.grade_id:
        raise CertificateSubmissionError(
            "A versão de regra não pertence ao curso e à grade da submissão."
        )
    category = next(
        (item for item in categories if item.get("category_id") == draft.category_id),
        None,
    )
    if category is None:
        raise CertificateSubmissionError(
            "A categoria da submissão não existe na versão de regra aplicada."
        )
    subcategory: dict[str, object] | None = None
    if draft.subtype is not None:
        children = category.get("subcategories")
        if not isinstance(children, list):
            raise CertificateSubmissionError("Snapshot publicado com subcategorias inválidas.")
        subcategory = next(
            (
                item
                for item in children
                if isinstance(item, dict)
                and item.get("subcategory_id") == draft.subtype
            ),
            None,
        )
        if subcategory is None:
            raise CertificateSubmissionError(
                "A subcategoria da submissão não existe na versão de regra aplicada."
            )

    applicable_limits: list[dict[str, object]] = []
    instant = applied_at.astimezone(UTC)
    for rule in rules:
        if rule.get("category_id") != draft.category_id:
            continue
        if rule.get("subcategory_id") not in {None, draft.subtype}:
            continue
        start = _optional_snapshot_datetime(rule.get("effective_from"))
        end = _optional_snapshot_datetime(rule.get("effective_to"))
        if start is not None and instant < start:
            continue
        if end is not None and instant >= end:
            continue
        start_year = rule.get("admission_year_start")
        end_year = rule.get("admission_year_end")
        if isinstance(start_year, int) and profile.admission_year < start_year:
            continue
        if isinstance(end_year, int) and profile.admission_year > end_year:
            continue
        applicable_limits.append(dict(rule))

    manual_review = bool(category.get("requires_manual_review"))
    if not applicable_limits and not manual_review:
        raise CertificateSubmissionError(
            "Nenhum parâmetro de cálculo publicado é aplicável à submissão."
        )
    minimum_hours = [
        item.get("required_hours")
        for item in requirements
        if item.get("nature") == CurricularRequirementNature.AC.value
        and isinstance(item.get("required_hours"), int)
    ]
    if not minimum_hours:
        raise CertificateSubmissionError(
            "A versão publicada não contém carga mínima AC completa."
        )

    return {
        "schema_version": 1,
        "course": dict(course),
        "grade": dict(grade),
        "validity": dict(validity),
        "category": {
            "category_id": category.get("category_id"),
            "name": category.get("name"),
        },
        "subcategory": (
            {
                "subcategory_id": subcategory.get("subcategory_id"),
                "name": subcategory.get("name"),
            }
            if subcategory is not None
            else None
        ),
        "nature": CurricularRequirementNature.AC.value,
        "calculation_parameters": {
            "unit_count": draft.unit_count,
            "potential_rule": draft.potential_rule,
            "requires_manual_review": manual_review,
            "rule_version_number": rule_version.version_number,
        },
        "limits": applicable_limits,
        "minimum_required_hours": max(minimum_hours),
        "declared_hours": draft.declared_hours,
        "calculated_hours": draft.potential_hours if draft.potential_hours is not None else 0,
        "approved_hours": 0,
        "manual_adjustment_hours": 0,
        "manual_adjustment_justification": None,
        "applied_by_user_id": applied_by_user_id,
        "applied_at": instant.isoformat(),
    }


def _snapshot_object(content: dict[str, object], key: str) -> dict[str, object]:
    value = content.get(key)
    if not isinstance(value, dict):
        raise CertificateSubmissionError(f"A versão publicada não contém {key} válido.")
    return value


def _snapshot_list(content: dict[str, object], key: str) -> list[dict[str, object]]:
    value = content.get(key)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise CertificateSubmissionError(f"A versão publicada não contém {key} válido.")
    return value  # type: ignore[return-value]


def _optional_snapshot_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CertificateSubmissionError("A versão publicada contém vigência inválida.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise CertificateSubmissionError(
            "A versão publicada contém vigência inválida."
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CertificateSubmissionError("A versão publicada contém vigência sem fuso.")
    return parsed.astimezone(UTC)


class CertificateMetadataService:
    def __init__(
        self,
        repository: CertificateMetadataRepository,
        *,
        evidence_storage: EvidenceStorage,
        max_upload_bytes: int,
        certificate_ocr: CertificateOcr | None = None,
        notification_service: NotificationService | None = None,
        operational_service: OperationalService | None = None,
        audit_service: AuditService | None = None,
        current_capability_repository: CurrentCapabilityRepository | None = None,
        current_account_repository: CurrentAccountRepository | None = None,
    ) -> None:
        self._repository = repository
        self._evidence_storage = evidence_storage
        self._max_upload_bytes = max_upload_bytes
        self._certificate_ocr = certificate_ocr or DisabledCertificateOcr()
        self._notification_service = notification_service
        self._operational_service = operational_service
        self._audit_service = audit_service
        self._current_capability_repository = current_capability_repository
        self._current_account_repository = current_account_repository

    def get_options_for_student(
        self,
        account: UserAccount,
    ) -> CertificateMetadataOptions:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="METADATA_OPTIONS",
        )
        profile = self._repository.get_academic_profile_by_user_id(account.user_id)
        if profile is None:
            return CertificateMetadataOptions(
                status=CurricularProgressStatus.SEM_PERFIL_ACADEMICO,
                course=None,
                grade=None,
                categories=(),
            )

        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="METADATA_OPTIONS",
            course_id=profile.course_id,
        )
        course, grade, requirements, rules = self._load_active_curricular_context(
            profile
        )
        if course is None or grade is None or not requirements:
            return CertificateMetadataOptions(
                status=CurricularProgressStatus.SEM_REGRA_CURRICULAR,
                course=course,
                grade=grade,
                categories=(),
            )

        category_options = self._available_category_options(
            profile,
            course,
            grade,
            requirements,
            rules,
        )
        if not category_options:
            return CertificateMetadataOptions(
                status=CurricularProgressStatus.SEM_REGRA_CURRICULAR,
                course=course,
                grade=grade,
                categories=(),
            )

        return CertificateMetadataOptions(
            status=CurricularProgressStatus.SEM_PROGRESSO,
            course=course,
            grade=grade,
            categories=tuple(category_options),
        )

    def create_metadata_for_student(
        self,
        account: UserAccount,
        command: CreateCertificateMetadataCommand,
    ) -> CertificateMetadataDraft:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="METADATA_CREATE",
        )
        self._require_confirmed_academic_binding(account)
        profile = self._repository.get_academic_profile_by_user_id(account.user_id)
        if profile is None:
            raise InvalidCertificateMetadataError(
                "Complete seu perfil acadêmico antes de preencher metadados de certificado."
            )

        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="METADATA_CREATE",
            course_id=profile.course_id,
        )
        course, grade, requirements, rules = self._load_active_curricular_context(
            profile
        )
        if course is None or grade is None or not requirements:
            raise InvalidCertificateMetadataError(
                "Não há regra curricular ativa para associar os metadados à grade do aluno."
            )

        category_options = {
            option.category_id: option
            for option in self._available_category_options(
                profile,
                course,
                grade,
                requirements,
                rules,
            )
        }
        category_id = _normalize_category_id(
            command.category_id,
            CurricularRequirementNature.AC,
        )
        if category_id not in category_options:
            raise InvalidCertificateMetadataError(
                "Selecione uma categoria disponível para sua grade curricular."
            )
        category_option = category_options[category_id]
        subtype = command.subtype.strip() if command.subtype else None
        valid_subtypes = set(category_option.subtypes)
        if category_option.requires_subtype and subtype is None:
            raise InvalidCertificateMetadataError(
                "Selecione uma subcategoria disponível para a categoria informada."
            )
        if subtype is not None and subtype not in valid_subtypes:
            raise InvalidCertificateMetadataError(
                "Subcategoria não pertence à categoria informada ou está inativa."
            )
        unit_count = command.unit_count
        if category_option.requires_unit_count and unit_count is None:
            raise InvalidCertificateMetadataError(
                f"Informe a quantidade de {category_option.calculation_unit}."
            )
        if unit_count is not None and (unit_count < 1 or unit_count > 1000):
            raise InvalidCertificateMetadataError(
                "A quantidade de unidades deve ficar entre 1 e 1000."
            )
        declared_hours = validate_declared_hours(command.declared_hours)
        regulatory_item = AC_ITEMS_BY_CATEGORY.get(category_id)
        consumed_in_semester = sum(
            certificate.homologated_hours
            for certificate in self._repository.list_submitted_certificates_by_user_id(
                account.user_id
            )
            if certificate.category_id == category_id
            and certificate.reference_semester == command.reference_semester
            and certificate.docente_status
            in {
                CertificateDocenteStatus.VALIDADO,
                CertificateDocenteStatus.VALIDADO_PARCIAL,
            }
        )
        potential_hours = (
            calculate_potential_hours(
                regulatory_item,
                documented_hours=declared_hours,
                unit_count=unit_count,
                subtype=subtype,
                consumed_in_semester=consumed_in_semester,
            )
            if regulatory_item is not None
            else None
        )
        potential_rule = (
            regulatory_item.rule_text
            if regulatory_item is not None
            else "Carga definida na análise docente; sem cálculo automático."
        )

        project_condition: ProjectCondition | None = None
        project_name: str | None = None
        scholarship_condition: ScholarshipCondition | None = None
        if command.project_condition is not None or command.project_name is not None:
            project_condition, project_name, _ = validate_project_and_scholarship(
                project_condition=command.project_condition,
                project_name=command.project_name,
                scholarship_condition=ScholarshipCondition.SEM_BOLSA.value,
            )
        if command.scholarship_condition is not None:
            _, _, scholarship_condition = validate_project_and_scholarship(
                project_condition=ProjectCondition.SEM_PROJETO.value,
                project_name=None,
                scholarship_condition=command.scholarship_condition,
            )

        now = datetime.now(UTC)
        draft = CertificateMetadataDraft(
            metadata_id=str(uuid4()),
            user_id=account.user_id,
            profile_id=profile.profile_id,
            course_id=course.course_id,
            grade_id=grade.grade_id,
            category_id=category_id,
            category_nature=CurricularRequirementNature.AC,
            subtype=subtype,
            activity_title=validate_activity_title(command.activity_title),
            declared_hours=declared_hours,
            realization_month=validate_realization_month(command.realization_month),
            realization_year=validate_realization_year(command.realization_year),
            reference_semester=validate_reference_semester(command.reference_semester),
            responsible_institution=normalize_required_text(
                command.responsible_institution,
                "a instituição responsável",
                160,
            ),
            proof_type=normalize_required_text(
                command.proof_type,
                "o tipo de comprovante",
                80,
            ),
            status=CertificateMetadataStatus.METADADOS_PREENCHIDOS,
            created_at=now,
            updated_at=now,
            unit_count=unit_count,
            potential_hours=potential_hours,
            potential_rule=potential_rule,
            version=1,
            lifecycle_status=CertificateDraftLifecycle.DRAFT,
            project_condition=project_condition,
            project_name=project_name,
            scholarship_condition=scholarship_condition,
        )
        return self._repository.save_certificate_metadata_draft(
            draft,
            audit_event=self._prepare_audit_event(
                actor=account,
                action_type="CERTIFICATE_METADATA_CREATED",
                detail=(
                    "entity=certificate_metadata;"
                    f"metadata_id={draft.metadata_id};result=SUCCESS"
                ),
            ),
        )

    def get_metadata_for_student(self, account: UserAccount, *, metadata_id: str) -> CertificateMetadataDraft:
        self._require_student_capability(account, Capability.SUBMIT_OWN_CERTIFICATES, operation="METADATA_READ", requested_id=metadata_id)
        draft = self._repository.get_certificate_metadata_draft_for_student(metadata_id, account.user_id)
        if draft is None:
            raise StudentCertificateAuthorizationError("Rascunho não encontrado para este aluno.")
        self._require_student_capability(account, Capability.SUBMIT_OWN_CERTIFICATES, operation="METADATA_READ", requested_id=metadata_id, course_id=draft.course_id)
        return draft

    def _require_confirmed_academic_binding(self, account: UserAccount) -> None:
        """Block the new academic flow while keeping legacy fixtures readable."""
        getter = getattr(
            self._repository, "get_academic_binding_status_by_user_id", None
        )
        if not callable(getter):
            return
        binding_status = getter(account.user_id)
        if binding_status is not None and binding_status != "CONFIRMED":
            raise InvalidCertificateMetadataError(
                "Submissão acadêmica exige vínculo confirmado pelo Professor Validador."
            )

    def get_resumable_metadata_for_student(
        self,
        account: UserAccount,
    ) -> CertificateMetadataDraft | None:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="METADATA_RESUME",
        )
        return self._repository.get_resumable_certificate_metadata_draft_for_student(
            account.user_id
        )

    def update_metadata_for_student(self, account: UserAccount, *, metadata_id: str, expected_version: int, command: CreateCertificateMetadataCommand) -> CertificateMetadataDraft:
        current = self.get_metadata_for_student(account, metadata_id=metadata_id)
        if current.version is None:
            raise CertificateDraftStateError("Rascunho legado sem versão não pode ser alterado.")
        submitted = self._repository.get_submitted_certificate_by_metadata_id_for_student(metadata_id, account.user_id)
        editable, _ = draft_mutation_permissions(lifecycle=current.lifecycle_status, submitted_status=submitted.docente_status if submitted else None)
        if not editable:
            raise CertificateDraftStateError("O estado atual não permite editar este rascunho.")
        if command.category_id != current.category_id:
            raise InvalidCertificateMetadataError("A categoria não pode ser alterada nesta correção.")
        project_condition, project_name, scholarship_condition = (
            validate_project_and_scholarship(
                project_condition=command.project_condition,
                project_name=command.project_name,
                scholarship_condition=command.scholarship_condition,
            )
        )
        now = datetime.now(UTC)
        updated = replace(
            current,
            activity_title=validate_activity_title(command.activity_title),
            declared_hours=validate_declared_hours(command.declared_hours),
            realization_month=validate_realization_month(command.realization_month),
            realization_year=validate_realization_year(command.realization_year),
            reference_semester=validate_reference_semester(command.reference_semester),
            responsible_institution=normalize_required_text(command.responsible_institution, "a instituição responsável", 160),
            proof_type=normalize_required_text(command.proof_type, "o tipo de comprovante", 80),
            subtype=command.subtype.strip() if command.subtype else None,
            unit_count=command.unit_count,
            updated_at=now,
            version=expected_version + 1,
            project_condition=project_condition,
            project_name=project_name,
            scholarship_condition=scholarship_condition,
        )
        saved = self._repository.update_certificate_metadata_draft_for_student(updated, expected_version=expected_version, audit_event=self._prepare_audit_event(actor=account, action_type="CERTIFICATE_METADATA_UPDATED", detail=f"entity=certificate_metadata;metadata_id={metadata_id};result=SUCCESS"))
        if saved is None:
            raise CertificateVersionConflictError("A versão do rascunho foi alterada.")
        return saved

    def withdraw_for_student(self, account: UserAccount, *, metadata_id: str, expected_version: int) -> CertificateMetadataDraft:
        current = self.get_metadata_for_student(account, metadata_id=metadata_id)
        submitted = self._repository.get_submitted_certificate_by_metadata_id_for_student(metadata_id, account.user_id)
        _, withdrawable = draft_mutation_permissions(lifecycle=current.lifecycle_status, submitted_status=submitted.docente_status if submitted else None)
        if not withdrawable:
            raise CertificateDraftStateError("O estado atual não permite retirar esta submissão.")
        withdrawn = self._repository.withdraw_certificate_for_student(metadata_id, account.user_id, expected_version=expected_version, withdrawn_at=datetime.now(UTC), audit_event=self._prepare_audit_event(actor=account, action_type="CERTIFICATE_WITHDRAWN", detail=f"entity=certificate_metadata;metadata_id={metadata_id};result=WITHDRAWN"))
        if withdrawn is None:
            raise CertificateVersionConflictError("A versão do rascunho foi alterada.")
        return withdrawn

    def attach_file_for_student(
        self,
        account: UserAccount,
        *,
        metadata_id: str,
        original_filename: str,
        content: bytes,
        content_type: str | None,
        expected_version: int | None = None,
        idempotency_key: str | None = None,
    ) -> CertificateFileReference:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="FILE_UPLOAD",
            requested_id=metadata_id,
        )
        draft = self._repository.get_certificate_metadata_draft_for_student(
            metadata_id,
            account.user_id,
        )
        if draft is None:
            self._record_denied_student_access(
                account,
                operation="FILE_UPLOAD",
                requested_id=metadata_id,
                reason="NOT_FOUND_OR_NOT_OWNED",
            )
            raise InvalidCertificateMetadataError(
                "Metadados de certificado não encontrados para este aluno."
            )
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="FILE_UPLOAD",
            requested_id=metadata_id,
            course_id=draft.course_id,
        )
        if draft.version is None:
            raise CertificateDraftStateError("Rascunho legado sem versão não pode receber anexos.")
        if expected_version is None:
            expected_version = draft.version
        if idempotency_key is None:
            idempotency_key = str(uuid4())
        idempotency_key = idempotency_key.strip()
        if not 8 <= len(idempotency_key) <= 200:
            raise CertificateIdempotencyConflictError(
                "Informe uma chave de idempotência opaca válida."
            )

        filename, extension, size_bytes = validate_certificate_file(
            original_filename=original_filename,
            content=content,
            declared_content_type=content_type,
            max_size_bytes=self._max_upload_bytes,
        )
        mime_type = ALLOWED_CERTIFICATE_FILE_TYPES[f".{extension}"]
        fingerprint = hashlib.sha256(
            b"\x00".join(
                (
                    content,
                    filename.encode("utf-8"),
                    (content_type or "").split(";", 1)[0].strip().lower().encode("ascii", "ignore"),
                )
            )
        ).hexdigest()
        idempotency_reader = getattr(
            self._repository,
            "get_certificate_file_reference_by_idempotency_key_for_student",
            None,
        )
        if idempotency_reader is not None:
            replay = idempotency_reader(metadata_id, account.user_id, idempotency_key)
            if isinstance(replay, CertificateFileReference):
                if replay.request_fingerprint != fingerprint or replay.detached_at is not None:
                    raise CertificateIdempotencyConflictError(
                        "A chave de idempotência já foi usada por outra intenção de upload."
                    )
                return replace(replay, idempotent_replay=True)
        now = datetime.now(UTC)
        file_id = str(uuid4())
        try:
            stored = self._evidence_storage.store(content)
        except EvidenceStorageError as exc:
            self._record_evidence_failure(
                account,
                operation="FILE_UPLOAD",
                resource_id=metadata_id,
                course_ids=(draft.course_id,),
                reason="STORAGE_FAILURE",
            )
            raise CertificateEvidenceUnavailableError(
                "O arquivo comprobatório não pôde ser armazenado com segurança."
            ) from exc
        if stored.size_bytes != size_bytes:
            try:
                self._evidence_storage.delete(stored.reference)
            finally:
                raise CertificateEvidenceConsistencyError(
                    "O armazenamento não confirmou o tamanho do arquivo recebido."
                )

        file_reference = CertificateFileReference(
            file_id=file_id,
            metadata_id=metadata_id,
            user_id=account.user_id,
            original_filename=filename,
            storage_reference=stored.reference,
            content_hash_algorithm=stored.integrity.algorithm,
            content_hash=stored.integrity.digest,
            extension=extension,
            size_bytes=size_bytes,
            mime_type=mime_type,
            uploaded_at=now,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
        )
        try:
            saved = self._repository.save_certificate_file_reference(
                file_reference,
                expected_version=expected_version,
                audit_event=self._prepare_audit_event(
                    actor=account,
                    action_type="CERTIFICATE_FILE_ATTACHED",
                    detail=(
                        "entity=certificate_metadata;"
                        f"metadata_id={metadata_id};result=SUCCESS"
                    ),
                ),
            )
            if saved.idempotent_replay:
                self._evidence_storage.delete(stored.reference)
            return saved
        except Exception as persistence_error:
            try:
                self._evidence_storage.delete(stored.reference)
            except EvidenceStorageError as compensation_error:
                self._record_evidence_failure(
                    account,
                    operation="FILE_UPLOAD",
                    resource_id=metadata_id,
                    course_ids=(draft.course_id,),
                    reason="DATABASE_AND_COMPENSATION_FAILURE",
                )
                raise CertificateEvidenceConsistencyError(
                    "A persistência do arquivo falhou e a compensação ficou pendente."
                ) from compensation_error
            self._record_evidence_failure(
                account,
                operation="FILE_UPLOAD",
                resource_id=metadata_id,
                course_ids=(draft.course_id,),
                reason="DATABASE_FAILURE_COMPENSATED",
            )
            raise persistence_error

    def list_files_for_student(
        self, account: UserAccount, *, metadata_id: str
    ) -> tuple[CertificateMetadataDraft, tuple[CertificateFileReference, ...]]:
        draft = self.get_metadata_for_student(account, metadata_id=metadata_id)
        reader = getattr(self._repository, "list_certificate_file_references_for_student")
        return draft, tuple(reader(metadata_id, account.user_id))

    def detach_file_for_student(
        self, account: UserAccount, *, metadata_id: str, file_id: str,
        expected_version: int,
    ) -> int:
        draft = self.get_metadata_for_student(account, metadata_id=metadata_id)
        self._require_student_capability(
            account, Capability.SUBMIT_OWN_CERTIFICATES,
            operation="FILE_DETACH", requested_id=metadata_id, course_id=draft.course_id,
        )
        version = self._repository.detach_certificate_file_reference_for_student(
            metadata_id, file_id, account.user_id,
            expected_version=expected_version,
            detached_at=datetime.now(UTC),
            audit_event=self._prepare_audit_event(
                actor=account,
                action_type="CERTIFICATE_FILE_DETACHED",
                detail=f"entity=certificate_metadata;metadata_id={metadata_id};result=SUCCESS",
            ),
        )
        if version is None:
            raise StudentCertificateAuthorizationError("Arquivo não encontrado para este aluno.")
        return version

    def extract_file_ocr_for_student(
        self,
        account: UserAccount,
        *,
        metadata_id: str,
        file_id: str,
        expected_version: int,
    ) -> tuple[CertificateMetadataDraft, CertificateFileReference, OcrResult]:
        draft = self.get_metadata_for_student(account, metadata_id=metadata_id)
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="FILE_OCR",
            requested_id=metadata_id,
            course_id=draft.course_id,
        )
        if draft.version is None or draft.version != expected_version:
            raise CertificateVersionConflictError("A versão do rascunho foi alterada.")
        if draft.lifecycle_status not in {CertificateDraftLifecycle.DRAFT, CertificateDraftLifecycle.CORRECTION}:
            raise CertificateDraftStateError("O estado atual do rascunho não permite OCR.")
        references = self._repository.list_certificate_file_references_for_student(
            metadata_id, account.user_id
        )
        reference = next((item for item in references if item.file_id == file_id), None)
        if reference is None:
            raise StudentCertificateAuthorizationError("Arquivo não encontrado para este aluno.")
        try:
            stored = self._evidence_storage.read(
                reference.storage_reference,
                expected_integrity=self._file_integrity(reference),
            )
        except EvidenceStorageError as exc:
            raise CertificateEvidenceUnavailableError(
                "O comprovante não pôde ser lido com segurança."
            ) from exc
        try:
            result = self._certificate_ocr.extract(stored.content, extension=reference.extension)
        except Exception as exc:
            self._record_ocr_event(account, draft, file_id=file_id, result=type(exc).__name__)
            raise
        self._record_ocr_event(account, draft, file_id=file_id, result=result.state)
        return draft, reference, result

    def _record_ocr_event(
        self,
        account: UserAccount,
        draft: CertificateMetadataDraft,
        *,
        file_id: str,
        result: str,
    ) -> None:
        if self._audit_service is None:
            return
        self._audit_service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(account.user_id),
                action_type="CERTIFICATE_OCR_REQUESTED",
                detail=(
                    f"entity=certificate_metadata;metadata_id={draft.metadata_id};"
                    f"file_id={file_id};result={result}"
                ),
                entity_type="certificate_metadata",
                entity_id=draft.metadata_id,
                course_id=draft.course_id,
                result=result,
            )
        )

    def submit_certificate_for_student(
        self,
        account: UserAccount,
        *,
        metadata_id: str,
        expected_version: int | None = None,
        document_date: date | None = None,
        late_justification: str | None = None,
    ) -> SubmittedCertificate:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="CERTIFICATE_SUBMIT",
            requested_id=metadata_id,
        )
        draft = self._repository.get_certificate_metadata_draft_for_student(
            metadata_id,
            account.user_id,
        )
        if draft is None:
            self._record_denied_student_access(
                account,
                operation="CERTIFICATE_SUBMIT",
                requested_id=metadata_id,
                reason="NOT_FOUND_OR_NOT_OWNED",
            )
            raise CertificateSubmissionError(
                "Metadados de certificado não encontrados para este aluno."
            )
        if draft.version is None:
            raise CertificateSubmissionError("Rascunho legado sem versão não pode ser alterado.")
        if expected_version is None:
            expected_version = draft.version
        if draft.version != expected_version:
            raise CertificateVersionConflictError("A versão do rascunho foi alterada.")
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="CERTIFICATE_SUBMIT",
            requested_id=metadata_id,
            course_id=draft.course_id,
        )

        existing_certificate = (
            self._repository.get_submitted_certificate_by_metadata_id_for_student(
                metadata_id,
                account.user_id,
            )
        )
        if existing_certificate is not None and (
            existing_certificate.docente_status
            is not CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO
        ):
            raise CertificateAlreadySubmittedError(
                "O estado atual do certificado não permite reenvio."
            )

        project_condition, project_name, scholarship_condition = (
            validate_project_and_scholarship(
                project_condition=(
                    draft.project_condition.value
                    if draft.project_condition is not None
                    else None
                ),
                project_name=draft.project_name,
                scholarship_condition=(
                    draft.scholarship_condition.value
                    if draft.scholarship_condition is not None
                    else None
                ),
            )
        )

        collection_reader = getattr(
            self._repository, "list_certificate_file_references_for_student", None
        )
        collection = (
            collection_reader(metadata_id, account.user_id)
            if collection_reader is not None
            else None
        )
        file_references = (
            list(collection)
            if isinstance(collection, (list, tuple))
            else [
                reference
                for reference in (
                    self._repository.get_certificate_file_reference_by_metadata_id_for_student(
                        metadata_id, account.user_id
                    ),
                )
                if reference is not None
            ]
        )
        if not 1 <= len(file_references) <= 5:
            raise CertificateSubmissionError(
                "A submissão exige uma coleção de um a cinco arquivos."
            )
        for file_reference in file_references:
            expected_integrity = self._file_integrity(file_reference)
            try:
                verification = self._evidence_storage.verify(
                    file_reference.storage_reference,
                    expected_integrity=expected_integrity,
                )
            except EvidenceStorageError as exc:
                raise CertificateEvidenceUnavailableError(
                    "A coleção de evidências não pôde ser verificada com segurança."
                ) from exc
            if (
                not verification.exists
                or verification.size_bytes != file_reference.size_bytes
                or (
                    expected_integrity is not None
                    and verification.integrity != expected_integrity
                )
            ):
                raise CertificateEvidenceConsistencyError(
                    "A coleção de evidências está incompleta ou inconsistente."
                )
        file_reference = file_references[0]

        now = datetime.now(UTC)
        profile = self._repository.get_academic_profile_by_user_id(account.user_id)
        if profile is None or profile.profile_id != draft.profile_id:
            raise CertificateSubmissionError(
                "O contexto acadêmico da submissão não está disponível."
            )
        rule_version = select_applicable_academic_rule_version(
            self._repository.list_active_academic_rule_versions(
                draft.course_id, draft.grade_id, now
            ),
            applied_at=now,
        )
        calculation_snapshot = build_academic_calculation_snapshot(
            rule_version=rule_version,
            draft=draft,
            profile=profile,
            applied_by_user_id=account.user_id,
            applied_at=now,
        )
        deadline_policy_reader = getattr(
            self._repository, "get_submission_deadline_policy", None
        )
        deadline_policy = (
            deadline_policy_reader(draft.course_id, now)
            if deadline_policy_reader is not None
            else None
        )
        deadline_assessment = (
            assess_submission_deadline(
                document_date=document_date, submitted_at=now,
                policy=deadline_policy, late_justification=late_justification,
            )
            if deadline_policy is not None
            else None
        )
        if deadline_assessment is not None:
            calculation_snapshot["submission_deadline"] = {
                "document_date": deadline_assessment.document_date.isoformat(),
                "deadline_date": deadline_assessment.deadline_date.isoformat(),
                "outside_deadline": deadline_assessment.outside_deadline,
                "policy_id": deadline_assessment.policy_id,
                "policy_version": deadline_assessment.policy_version,
                "months": deadline_assessment.months,
            }
        revision_number = (
            existing_certificate.revision_number + 1
            if existing_certificate is not None
            else 1
        )
        certificate = SubmittedCertificate(
            certificate_id=(
                existing_certificate.certificate_id
                if existing_certificate is not None
                else str(uuid4())
            ),
            metadata_id=draft.metadata_id,
            file_id=file_reference.file_id,
            user_id=account.user_id,
            profile_id=draft.profile_id,
            course_id=draft.course_id,
            grade_id=draft.grade_id,
            category_id=draft.category_id,
            category_nature=draft.category_nature,
            subtype=draft.subtype,
            docente_status=CertificateDocenteStatus.SUBMETIDO,
            institutional_status=(
                CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL
            ),
            homologated_hours=0,
            submitted_at=now,
            academic_rule_version_id=rule_version.rule_version_id,
            academic_rule_checksum=rule_version.checksum,
            academic_calculation_snapshot=calculation_snapshot,
            document_date=(deadline_assessment.document_date if deadline_assessment else None),
            deadline_policy_id=(deadline_assessment.policy_id if deadline_assessment else None),
            deadline_policy_version=(deadline_assessment.policy_version if deadline_assessment else None),
            deadline_months=(deadline_assessment.months if deadline_assessment else None),
            deadline_date=(deadline_assessment.deadline_date if deadline_assessment else None),
            submitted_outside_deadline=(deadline_assessment.outside_deadline if deadline_assessment else None),
            late_submission_justification=(late_justification.strip() if deadline_assessment and late_justification else None),
            revision_id=str(uuid4()),
            revision_number=revision_number,
            project_condition=project_condition,
            project_name=project_name,
            scholarship_condition=scholarship_condition,
        )
        audit_event = self._prepare_audit_event(
            actor=account,
            action_type=(
                "CERTIFICATE_RESUBMITTED"
                if existing_certificate is not None
                else "CERTIFICATE_SUBMITTED"
            ),
            detail=(
                f"entity=certificate;certificate_id={certificate.certificate_id};"
                f"revision_id={certificate.revision_id};revision_number={revision_number};"
                f"result=SUBMETIDO;outside_deadline={bool(deadline_assessment and deadline_assessment.outside_deadline)}"
            ),
            entity_type="certificate",
            entity_id=certificate.certificate_id,
            course_id=certificate.course_id,
            result="SUBMETIDO",
        )
        operational_messages = self._submission_operational_messages(certificate)
        submitted_certificate = self._repository.save_submitted_certificate(
            certificate,
            file_references=tuple(file_references),
            expected_version=expected_version,
            audit_event=audit_event,
            operational_messages=operational_messages,
        )
        if self._operational_service is not None:
            self._drain_operational_notifications()
        elif self._notification_service is not None:
            self._notification_service.notify_certificate_submitted(submitted_certificate)
            for assignment in self._repository.list_active_validators_for_course(
                submitted_certificate.course_id
            ):
                self._notification_service.notify_certificate_available_for_docente(
                    assignment.user_id,
                    submitted_certificate,
                )
        return submitted_certificate

    def list_submitted_certificates_for_student(
        self,
        account: UserAccount,
    ) -> list[SubmittedCertificateSummary]:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="CERTIFICATE_HISTORY",
        )
        return self._repository.list_submitted_certificates_by_user_id(
            account.user_id,
        )

    def list_certificate_revisions_for_student(
        self, account: UserAccount, *, certificate_id: str
    ) -> list[CertificateRevision]:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="CERTIFICATE_REVISIONS",
            requested_id=certificate_id,
        )
        return self._repository.list_certificate_revisions_for_student(
            certificate_id, account.user_id
        )

    def list_certificate_timeline_for_student(
        self, account: UserAccount, *, certificate_id: str
    ) -> list[AcademicTimelineEntry]:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="CERTIFICATE_TIMELINE",
            requested_id=certificate_id,
        )
        return self._repository.list_certificate_timeline_for_student(
            certificate_id, account.user_id
        )

    def list_certificate_revisions_for_validator(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
    ) -> list[CertificateRevision]:
        self._require_validator_capability(
            account,
            Capability.VALIDATE_CERTIFICATES,
            operation="CERTIFICATE_REVISIONS",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        return self._repository.list_certificate_revisions_by_course_ids(
            certificate_id, course_ids
        )

    def get_certificate_revision_file_for_student(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        revision_id: str,
        file_id: str | None = None,
    ) -> ValidatorCertificateFile | None:
        self._require_student_capability(
            account,
            Capability.SUBMIT_OWN_CERTIFICATES,
            operation="REVISION_FILE_DOWNLOAD",
            requested_id=certificate_id,
        )
        file_reference = self._repository.get_certificate_revision_file_for_student(
            certificate_id, revision_id, account.user_id, file_id
        )
        if file_reference is None:
            return None
        return self._read_authorized_certificate_file(
            account,
            file_reference=file_reference,
            operation="REVISION_FILE_DOWNLOAD",
            resource_id=f"{certificate_id}:{revision_id}",
            course_ids=(),
        )

    def get_certificate_revision_file_for_validator(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        revision_id: str,
        course_ids: tuple[str, ...],
        file_id: str | None = None,
    ) -> ValidatorCertificateFile | None:
        self._require_validator_capability(
            account,
            Capability.VALIDATE_CERTIFICATES,
            operation="REVISION_FILE_DOWNLOAD",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        file_reference = self._repository.get_certificate_revision_file_by_course_ids(
            certificate_id, revision_id, course_ids, file_id
        )
        if file_reference is None:
            return None
        return self._read_authorized_certificate_file(
            account,
            file_reference=file_reference,
            operation="REVISION_FILE_DOWNLOAD",
            resource_id=f"{certificate_id}:{revision_id}",
            course_ids=course_ids,
        )

    def get_current_file_for_student(
        self, account: UserAccount, *, metadata_id: str, file_id: str
    ) -> ValidatorCertificateFile | None:
        draft, files = self.list_files_for_student(account, metadata_id=metadata_id)
        reference = next((item for item in files if item.file_id == file_id), None)
        if reference is None:
            return None
        return self._read_authorized_certificate_file(
            account,
            file_reference=reference,
            operation="DRAFT_FILE_DOWNLOAD",
            resource_id=f"{metadata_id}:{file_id}",
            course_ids=(draft.course_id,),
        )

    def list_certificate_timeline_for_validator(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
    ) -> list[AcademicTimelineEntry]:
        self._ensure_validator_has_course_scope(course_ids)
        include_docente = self._has_validator_capability(
            account, Capability.VALIDATE_CERTIFICATES
        )
        include_institutional = self._has_validator_capability(
            account, Capability.MANAGE_INSTITUTIONAL_FOLLOWUP
        )
        if not (include_docente or include_institutional):
            raise InvalidValidatorQueueAccessError(
                "Conta sem capacidade para consultar a linha do tempo acadêmica."
            )
        return self._repository.list_certificate_timeline_by_course_ids(
            certificate_id,
            course_ids,
            include_docente=include_docente,
            include_institutional=include_institutional,
        )

    def notification_event_types_for_validator(
        self, account: UserAccount
    ) -> frozenset[NotificationEventType]:
        can_validate = self._has_validator_capability(
            account, Capability.VALIDATE_CERTIFICATES
        )
        can_manage = self._has_validator_capability(
            account, Capability.MANAGE_INSTITUTIONAL_FOLLOWUP
        )
        can_reprocess = self._has_validator_capability(
            account, Capability.REPROCESS_TASKS
        )
        events: set[NotificationEventType] = set()
        if can_validate:
            events.add(NotificationEventType.PENDENCIA_VALIDACAO_CRIADA)
        if can_reprocess and (can_validate or can_manage):
            events.add(NotificationEventType.INTERVENCAO_OPERACIONAL_REQUERIDA)
        return frozenset(events)

    def list_validator_queue_certificates(
        self,
        account: UserAccount,
        *,
        course_ids: tuple[str, ...],
        filters: ValidatorQueueFilters | None,
        limit: int,
    ) -> list[ValidatorQueueCertificateSummary]:
        self._require_validator_capability(
            account,
            Capability.VALIDATE_CERTIFICATES,
            operation="QUEUE_LIST",
            resource_id="validator-queue",
        )
        if limit < 1 or limit > 100:
            raise InvalidValidatorQueueAccessError(
                "Limite da fila do validador deve ficar entre 1 e 100."
            )
        normalized_filters = _normalize_validator_queue_filters(filters)
        if not course_ids:
            return []
        return self._repository.list_submitted_certificates_by_course_ids(
            course_ids,
            filters=normalized_filters,
            limit=limit,
        )

    def get_validator_certificate_detail(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
        required_capability: Capability = Capability.VALIDATE_CERTIFICATES,
    ) -> ValidatorCertificateDetail | None:
        self._require_validator_capability(
            account,
            required_capability,
            operation="FILE_METADATA_READ",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        detail = self._repository.get_validator_certificate_detail_by_course_ids(
            certificate_id,
            course_ids,
        )
        if detail is None:
            return None

        return ValidatorCertificateDetail(
            certificate_id=detail.certificate_id,
            student_name=detail.student_name,
            student_enrollment=detail.student_enrollment,
            course_name=detail.course_name,
            course_code=detail.course_code,
            grade_name=detail.grade_name,
            category_id=detail.category_id,
            category_nature=detail.category_nature,
            subtype=detail.subtype,
            activity_title=detail.activity_title,
            declared_hours=detail.declared_hours,
            realization_month=detail.realization_month,
            realization_year=detail.realization_year,
            reference_semester=detail.reference_semester,
            responsible_institution=detail.responsible_institution,
            proof_type=detail.proof_type,
            original_filename=detail.original_filename,
            file_extension=detail.file_extension,
            file_size_bytes=detail.file_size_bytes,
            file_mime_type=detail.file_mime_type,
            file_uploaded_at=detail.file_uploaded_at,
            file_available=self._certificate_file_is_available(
                certificate_id=certificate_id,
                course_ids=course_ids,
            ),
            docente_status=detail.docente_status,
            institutional_status=detail.institutional_status,
            homologated_hours=detail.homologated_hours,
            decision_justification=detail.decision_justification,
            decision_author_name=detail.decision_author_name,
            decided_at=detail.decided_at,
            decision_history=detail.decision_history,
            institutional_forwarding=detail.institutional_forwarding,
            submitted_at=detail.submitted_at,
            user_id=detail.user_id,
            course_id=detail.course_id,
            grade_id=detail.grade_id,
            proposed_category_id=detail.proposed_category_id,
            proposed_subtype=detail.proposed_subtype,
            final_category_id=detail.final_category_id,
            final_subtype=detail.final_subtype,
            unit_count=detail.unit_count,
            potential_hours=detail.potential_hours,
            potential_rule=detail.potential_rule,
            maximum_allowed_hours=detail.maximum_allowed_hours,
            final_category_options=tuple(self._decision_category_options(detail)),
            revision_id=detail.revision_id,
            revision_number=detail.revision_number,
            project_condition=detail.project_condition,
            project_name=detail.project_name,
            scholarship_condition=detail.scholarship_condition,
        )

    def get_validator_institutional_context(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
    ) -> ValidatorCertificateDetail | None:
        self._require_validator_capability(
            account,
            Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
            operation="INSTITUTIONAL_CONTEXT",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        return self._repository.get_validator_certificate_detail_by_course_ids(
            certificate_id, course_ids
        )

    def decide_validator_certificate(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
        decision: str,
        homologated_hours: int | None,
        justification: str | None,
        final_category_id: str | None = None,
        final_subtype: str | None = None,
    ) -> ValidatorCertificateDetail | None:
        self._require_validator_capability(
            account,
            Capability.VALIDATE_CERTIFICATES,
            operation="CERTIFICATE_DECISION",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        detail = self._repository.get_validator_certificate_detail_by_course_ids(
            certificate_id,
            course_ids,
        )
        if detail is None:
            return None

        selected_category_id = final_category_id or detail.proposed_category_id or detail.category_id
        profile = self._repository.get_academic_profile_by_user_id(detail.user_id)
        if profile is None or profile.grade_id != detail.grade_id:
            raise InvalidCertificateMetadataError(
                "O contexto acadêmico do certificado não está disponível."
            )
        categories = {
            category.category_id: category
            for category in self._repository.list_active_activity_categories(profile.course_id)
            if category.nature == CurricularRequirementNature.AC
        }
        selected_category = categories.get(selected_category_id)
        if selected_category is None:
            raise InvalidCertificateMetadataError(
                "A categoria final não pertence ao catálogo ativo da grade."
            )
        rules = self._repository.list_active_curricular_rules(
            detail.grade_id,
            profile.admission_year,
        )
        applicable_rules = [
            rule for rule in rules
            if rule.category_id == selected_category_id
            and (rule.subtype is None or rule.subtype == final_subtype)
        ]
        if not selected_category.requires_manual_review and not applicable_rules:
            raise InvalidCertificateMetadataError(
                "A categoria final não possui regra aplicável à grade do aluno."
            )
        if selected_category.subcategories:
            valid_subtypes = {
                subcategory.subcategory_id
                for subcategory in selected_category.subcategories
                if subcategory.active
            }
            if final_subtype not in valid_subtypes:
                raise InvalidCertificateMetadataError(
                    "Selecione a modalidade da categoria final."
                )
        regulatory_item = AC_ITEMS_BY_CATEGORY.get(selected_category_id)
        approved_in_category = [
            certificate
            for certificate in self._repository.list_submitted_certificates_by_user_id(
                detail.user_id
            )
            if certificate.certificate_id != certificate_id
            and certificate.category_id == selected_category_id
            and certificate.docente_status in {
                CertificateDocenteStatus.VALIDADO,
                CertificateDocenteStatus.VALIDADO_PARCIAL,
            }
        ]
        consumed_in_semester = sum(
            certificate.homologated_hours
            for certificate in approved_in_category
            if certificate.reference_semester == detail.reference_semester
        )
        consumed_in_category = sum(
            certificate.homologated_hours for certificate in approved_in_category
        )
        maximum_allowed = (
            calculate_potential_hours(
                regulatory_item,
                documented_hours=detail.declared_hours,
                unit_count=detail.unit_count,
                subtype=final_subtype,
                consumed_in_semester=consumed_in_semester,
            )
            if regulatory_item is not None
            else self._maximum_from_persisted_rules(
                detail.declared_hours,
                applicable_rules,
                consumed_in_semester=consumed_in_semester,
                consumed_in_category=consumed_in_category,
            )
        )
        if maximum_allowed is None:
            raise InvalidCertificateMetadataError(
                "Não foi possível determinar o teto da categoria final com os dados informados."
            )

        validated_decision = validate_validator_certificate_decision(
            decision=decision,
            homologated_hours=homologated_hours,
            declared_hours=maximum_allowed,
            justification=justification,
        )
        if (
            detail.docente_status == validated_decision.docente_status
            and detail.homologated_hours == validated_decision.homologated_hours
            and (detail.final_category_id or detail.proposed_category_id)
            == selected_category_id
            and detail.final_subtype == final_subtype
            and detail.decision_justification == validated_decision.justification
        ):
            raise InvalidCertificateMetadataError(
                "Esta decisão docente já está registrada para o certificado."
            )
        decided_at = datetime.now(UTC)
        updated_detail = (
            self._repository.update_validator_certificate_decision_by_course_ids(
                certificate_id,
                course_ids,
                docente_status=validated_decision.docente_status,
                homologated_hours=validated_decision.homologated_hours,
                decision_justification=validated_decision.justification,
                decision_author_user_id=account.user_id,
                final_category_id=selected_category_id,
                final_subtype=final_subtype,
                expected_revision_id=detail.revision_id or "",
                decided_at=decided_at,
                audit_event=self._prepare_audit_event(
                    actor=account,
                    action_type="TEACHER_DECISION_RECORDED",
                    detail=(
                        f"entity=certificate;certificate_id={certificate_id};"
                        f"docente_status={validated_decision.docente_status.value}"
                        f";proposed_category_id={detail.proposed_category_id or detail.category_id}"
                        f";final_category_id={selected_category_id}"
                    ),
                    entity_type="certificate",
                    entity_id=certificate_id,
                    course_id=detail.course_id,
                    result=validated_decision.docente_status.value,
                ),
                operational_messages=self._docente_decision_operational_messages(
                    detail,
                    validated_decision.docente_status.value,
                    justification=validated_decision.justification,
                    homologated_hours=validated_decision.homologated_hours,
                    created_by_user_id=account.user_id,
                ),
            )
        )
        if updated_detail is None:
            return None

        if self._operational_service is not None:
            self._drain_operational_notifications()
        elif self._notification_service is not None:
            self._notification_service.notify_docente_status_changed(updated_detail)

        return ValidatorCertificateDetail(
            certificate_id=updated_detail.certificate_id,
            student_name=updated_detail.student_name,
            student_enrollment=updated_detail.student_enrollment,
            course_name=updated_detail.course_name,
            course_code=updated_detail.course_code,
            grade_name=updated_detail.grade_name,
            category_id=updated_detail.category_id,
            category_nature=updated_detail.category_nature,
            subtype=updated_detail.subtype,
            activity_title=updated_detail.activity_title,
            declared_hours=updated_detail.declared_hours,
            realization_month=updated_detail.realization_month,
            realization_year=updated_detail.realization_year,
            reference_semester=updated_detail.reference_semester,
            responsible_institution=updated_detail.responsible_institution,
            proof_type=updated_detail.proof_type,
            original_filename=updated_detail.original_filename,
            file_extension=updated_detail.file_extension,
            file_size_bytes=updated_detail.file_size_bytes,
            file_mime_type=updated_detail.file_mime_type,
            file_uploaded_at=updated_detail.file_uploaded_at,
            file_available=self._certificate_file_is_available(
                certificate_id=certificate_id,
                course_ids=course_ids,
            ),
            docente_status=updated_detail.docente_status,
            institutional_status=updated_detail.institutional_status,
            homologated_hours=updated_detail.homologated_hours,
            decision_justification=updated_detail.decision_justification,
            decision_author_name=updated_detail.decision_author_name,
            decided_at=updated_detail.decided_at,
            decision_history=updated_detail.decision_history,
            institutional_forwarding=updated_detail.institutional_forwarding,
            submitted_at=updated_detail.submitted_at,
            user_id=updated_detail.user_id,
            course_id=updated_detail.course_id,
            grade_id=updated_detail.grade_id,
            proposed_category_id=updated_detail.proposed_category_id,
            proposed_subtype=updated_detail.proposed_subtype,
            final_category_id=updated_detail.final_category_id,
            final_subtype=updated_detail.final_subtype,
            unit_count=updated_detail.unit_count,
            potential_hours=updated_detail.potential_hours,
            potential_rule=updated_detail.potential_rule,
            maximum_allowed_hours=maximum_allowed,
            final_category_options=tuple(self._decision_category_options(updated_detail)),
            revision_id=updated_detail.revision_id,
            revision_number=updated_detail.revision_number,
            project_condition=updated_detail.project_condition,
            project_name=updated_detail.project_name,
            scholarship_condition=updated_detail.scholarship_condition,
        )

    def register_validator_institutional_forwarding(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
        command: RegisterInstitutionalForwardingCommand,
    ) -> ValidatorCertificateDetail | None:
        self._require_validator_capability(
            account,
            Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
            operation="INSTITUTIONAL_FORWARDING",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        today = datetime.now(UTC).date()
        forwarding = validate_institutional_forwarding(
            protocol_reference=command.protocol_reference,
            forwarded_at=command.forwarded_at,
            today=today,
        )
        registered_at = datetime.now(UTC)
        updated_detail = (
            self._repository.register_validator_institutional_forwarding_by_course_ids(
                certificate_id,
                course_ids,
                protocol_reference=forwarding.protocol_reference,
                forwarded_at=forwarding.forwarded_at,
                responsible_user_id=account.user_id,
                registered_at=registered_at,
                audit_event=self._prepare_audit_event(
                    actor=account,
                    action_type="INSTITUTIONAL_FORWARDING_RECORDED",
                    detail=(
                        f"entity=certificate;certificate_id={certificate_id};"
                        "institutional_status=ENCAMINHADO_PARA_TRAMITACAO"
                    ),
                    entity_type="certificate",
                    entity_id=certificate_id,
                    course_id=course_ids[0] if course_ids else None,
                    result="ENCAMINHADO_PARA_TRAMITACAO",
                ),
                operational_messages=self._institutional_operational_messages(
                    certificate_id=certificate_id,
                    created_by_user_id=account.user_id,
                    detail_getter=lambda: self._repository.get_validator_certificate_detail_by_course_ids(
                        certificate_id,
                        course_ids,
                    ),
                    status="ENCAMINHADO_PARA_TRAMITACAO",
                ),
            )
        )
        if updated_detail is None:
            return None

        if self._operational_service is not None:
            self._drain_operational_notifications()

        return ValidatorCertificateDetail(
            certificate_id=updated_detail.certificate_id,
            student_name=updated_detail.student_name,
            student_enrollment=updated_detail.student_enrollment,
            course_name=updated_detail.course_name,
            course_code=updated_detail.course_code,
            grade_name=updated_detail.grade_name,
            category_id=updated_detail.category_id,
            category_nature=updated_detail.category_nature,
            subtype=updated_detail.subtype,
            activity_title=updated_detail.activity_title,
            declared_hours=updated_detail.declared_hours,
            realization_month=updated_detail.realization_month,
            realization_year=updated_detail.realization_year,
            reference_semester=updated_detail.reference_semester,
            responsible_institution=updated_detail.responsible_institution,
            proof_type=updated_detail.proof_type,
            original_filename=updated_detail.original_filename,
            file_extension=updated_detail.file_extension,
            file_size_bytes=updated_detail.file_size_bytes,
            file_mime_type=updated_detail.file_mime_type,
            file_uploaded_at=updated_detail.file_uploaded_at,
            file_available=self._certificate_file_is_available(
                certificate_id=certificate_id,
                course_ids=course_ids,
            ),
            docente_status=updated_detail.docente_status,
            institutional_status=updated_detail.institutional_status,
            homologated_hours=updated_detail.homologated_hours,
            decision_justification=updated_detail.decision_justification,
            decision_author_name=updated_detail.decision_author_name,
            decided_at=updated_detail.decided_at,
            decision_history=updated_detail.decision_history,
            institutional_forwarding=updated_detail.institutional_forwarding,
            submitted_at=updated_detail.submitted_at,
            user_id=updated_detail.user_id,
            course_id=updated_detail.course_id,
            grade_id=updated_detail.grade_id,
            proposed_category_id=updated_detail.proposed_category_id,
            proposed_subtype=updated_detail.proposed_subtype,
            final_category_id=updated_detail.final_category_id,
            final_subtype=updated_detail.final_subtype,
            unit_count=updated_detail.unit_count,
            potential_hours=updated_detail.potential_hours,
            potential_rule=updated_detail.potential_rule,
            final_category_options=tuple(self._decision_category_options(updated_detail)),
            revision_id=updated_detail.revision_id,
            revision_number=updated_detail.revision_number,
            project_condition=updated_detail.project_condition,
            project_name=updated_detail.project_name,
            scholarship_condition=updated_detail.scholarship_condition,
        )

    def update_validator_institutional_status(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
        command: UpdateInstitutionalStatusCommand,
    ) -> ValidatorCertificateDetail | None:
        self._require_validator_capability(
            account,
            Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
            operation="INSTITUTIONAL_STATUS",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        institutional_status = validate_institutional_status_update(
            status=command.status,
        )
        updated_detail = (
            self._repository.update_validator_institutional_status_by_course_ids(
                certificate_id,
                course_ids,
                institutional_status=institutional_status,
                responsible_user_id=account.user_id,
                registered_at=datetime.now(UTC),
                audit_event=self._prepare_audit_event(
                    actor=account,
                    action_type="INSTITUTIONAL_STATUS_UPDATED",
                    detail=(
                        f"entity=certificate;certificate_id={certificate_id};"
                        f"institutional_status={institutional_status.status.value}"
                    ),
                    entity_type="certificate",
                    entity_id=certificate_id,
                    course_id=course_ids[0] if course_ids else None,
                    result=institutional_status.status.value,
                ),
                operational_messages=self._institutional_operational_messages(
                    certificate_id=certificate_id,
                    created_by_user_id=account.user_id,
                    detail_getter=lambda: self._repository.get_validator_certificate_detail_by_course_ids(
                        certificate_id,
                        course_ids,
                    ),
                    status=institutional_status.status.value,
                ),
            )
        )
        if updated_detail is None:
            return None

        if self._operational_service is not None:
            self._drain_operational_notifications()
        elif (
            self._notification_service is not None
            and updated_detail.institutional_status
            is CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
        ):
            self._notification_service.notify_institutional_status_changed(
                updated_detail
            )

        return ValidatorCertificateDetail(
            certificate_id=updated_detail.certificate_id,
            student_name=updated_detail.student_name,
            student_enrollment=updated_detail.student_enrollment,
            course_name=updated_detail.course_name,
            course_code=updated_detail.course_code,
            grade_name=updated_detail.grade_name,
            category_id=updated_detail.category_id,
            category_nature=updated_detail.category_nature,
            subtype=updated_detail.subtype,
            activity_title=updated_detail.activity_title,
            declared_hours=updated_detail.declared_hours,
            realization_month=updated_detail.realization_month,
            realization_year=updated_detail.realization_year,
            reference_semester=updated_detail.reference_semester,
            responsible_institution=updated_detail.responsible_institution,
            proof_type=updated_detail.proof_type,
            original_filename=updated_detail.original_filename,
            file_extension=updated_detail.file_extension,
            file_size_bytes=updated_detail.file_size_bytes,
            file_mime_type=updated_detail.file_mime_type,
            file_uploaded_at=updated_detail.file_uploaded_at,
            file_available=self._certificate_file_is_available(
                certificate_id=certificate_id,
                course_ids=course_ids,
            ),
            docente_status=updated_detail.docente_status,
            institutional_status=updated_detail.institutional_status,
            homologated_hours=updated_detail.homologated_hours,
            decision_justification=updated_detail.decision_justification,
            decision_author_name=updated_detail.decision_author_name,
            decided_at=updated_detail.decided_at,
            decision_history=updated_detail.decision_history,
            institutional_forwarding=updated_detail.institutional_forwarding,
            submitted_at=updated_detail.submitted_at,
            user_id=updated_detail.user_id,
            course_id=updated_detail.course_id,
            grade_id=updated_detail.grade_id,
            proposed_category_id=updated_detail.proposed_category_id,
            proposed_subtype=updated_detail.proposed_subtype,
            final_category_id=updated_detail.final_category_id,
            final_subtype=updated_detail.final_subtype,
            unit_count=updated_detail.unit_count,
            potential_hours=updated_detail.potential_hours,
            potential_rule=updated_detail.potential_rule,
            final_category_options=tuple(self._decision_category_options(updated_detail)),
            revision_id=updated_detail.revision_id,
            revision_number=updated_detail.revision_number,
            project_condition=updated_detail.project_condition,
            project_name=updated_detail.project_name,
            scholarship_condition=updated_detail.scholarship_condition,
        )

    def get_validator_certificate_file(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
        file_id: str | None = None,
    ) -> ValidatorCertificateFile | None:
        self._require_validator_capability(
            account,
            Capability.VALIDATE_CERTIFICATES,
            operation="FILE_DOWNLOAD",
            resource_id=certificate_id,
        )
        self._ensure_validator_has_course_scope(course_ids)
        file_reference = (
            self._repository.get_validator_certificate_file_by_course_ids(
                certificate_id,
                course_ids,
                file_id,
            )
        )
        if file_reference is None:
            return None
        return self._read_authorized_certificate_file(
            account,
            file_reference=file_reference,
            operation="FILE_DOWNLOAD",
            resource_id=certificate_id,
            course_ids=course_ids,
        )

    def _read_authorized_certificate_file(
        self,
        account: UserAccount,
        *,
        file_reference: CertificateFileReference,
        operation: str,
        resource_id: str,
        course_ids: tuple[str, ...],
    ) -> ValidatorCertificateFile | None:
        expected_integrity = self._file_integrity(file_reference)
        try:
            evidence = self._evidence_storage.read(
                file_reference.storage_reference,
                expected_integrity=expected_integrity,
            )
        except EvidenceNotFoundError:
            self._record_evidence_failure(
                account,
                operation=operation,
                resource_id=resource_id,
                course_ids=course_ids,
                reason="NOT_FOUND",
            )
            return None
        except (EvidenceIntegrityError, EvidenceStorageError) as exc:
            self._record_evidence_failure(
                account,
                operation=operation,
                resource_id=resource_id,
                course_ids=course_ids,
                reason="INTEGRITY_OR_STORAGE_FAILURE",
            )
            raise CertificateEvidenceUnavailableError(
                "A integridade do arquivo comprobatório não pôde ser confirmada."
            ) from exc

        if evidence.size_bytes != file_reference.size_bytes:
            self._record_evidence_failure(
                account,
                operation=operation,
                resource_id=resource_id,
                course_ids=course_ids,
                reason="SIZE_MISMATCH",
            )
            raise CertificateEvidenceUnavailableError(
                "A integridade do arquivo comprobatório não pôde ser confirmada."
            )

        if expected_integrity is None:
            backfilled = self._repository.backfill_certificate_file_integrity(
                file_reference.file_id,
                storage_reference=file_reference.storage_reference,
                content_hash_algorithm=evidence.integrity.algorithm,
                content_hash=evidence.integrity.digest,
            )
            if not backfilled:
                self._record_evidence_failure(
                    account,
                    operation=operation,
                    resource_id=resource_id,
                    course_ids=course_ids,
                    reason="LEGACY_INTEGRITY_BACKFILL_FAILED",
                )
                raise CertificateEvidenceConsistencyError(
                    "A integridade histórica não pôde ser registrada com segurança."
                )

        self._record_evidence_success(
            account,
            operation=operation,
            resource_id=resource_id,
            course_ids=course_ids,
        )
        return ValidatorCertificateFile(
            original_filename=file_reference.original_filename,
            content=evidence.content,
            mime_type=file_reference.mime_type,
            size_bytes=file_reference.size_bytes,
        )

    @property
    def max_upload_bytes(self) -> int:
        return self._max_upload_bytes

    def _prepare_audit_event(
        self,
        *,
        actor: UserAccount,
        action_type: str,
        detail: str,
        entity_type: str | None = None,
        entity_id: str | None = None,
        course_id: str | None = None,
        result: str | None = None,
    ) -> AuditEvent:
        if self._audit_service is None:
            raise RuntimeError("Audit service is required for certificate mutations.")
        return self._audit_service.prepare_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type=action_type,
                detail=detail,
                entity_type=entity_type,
                entity_id=entity_id,
                course_id=course_id,
                result=result,
            )
        )

    def _submission_operational_messages(
        self,
        certificate: SubmittedCertificate,
    ) -> tuple[tuple[object, object], ...]:
        is_resubmission = certificate.revision_number > 1
        student_event = (
            NotificationEventType.REENVIO_RECEBIDO
            if is_resubmission
            else NotificationEventType.SUBMISSAO_RECEBIDA
        )
        event_reason = "REENVIO" if is_resubmission else "NOVA_SUBMISSAO"
        revision_reference = certificate.revision_id or certificate.certificate_id
        intents = [
            InternalNotificationIntent(
                event_type=student_event,
                related_entity_type="submitted_certificate",
                related_entity_id=certificate.certificate_id,
                course_id=certificate.course_id,
                recipient_user_id=certificate.user_id,
                title=("Reenvio recebido" if is_resubmission else "Submissão recebida"),
                message=(
                    ("Reenvio" if is_resubmission else "Envio")
                    + " recebido pelo SGI. O certificado ficará disponível "
                    "para análise docente, sem confirmação automática no IdUFF."
                ),
                discriminator=f"student:{revision_reference}",
                event_reason=event_reason,
                academic_state=CertificateDocenteStatus.SUBMETIDO.value,
                revision_id=certificate.revision_id,
                created_by_user_id=certificate.user_id,
            )
        ]
        intents.extend(
            InternalNotificationIntent(
                event_type=NotificationEventType.PENDENCIA_VALIDACAO_CRIADA,
                related_entity_type="submitted_certificate",
                related_entity_id=certificate.certificate_id,
                course_id=certificate.course_id,
                recipient_user_id=assignment.user_id,
                title="Pendência de validação",
                message=(
                    f"O certificado {certificate.certificate_id} foi submetido e "
                    "está disponível na fila docente do curso vinculado."
                ),
                discriminator=f"{event_reason}:{revision_reference}",
                event_reason=event_reason,
                academic_state=CertificateDocenteStatus.SUBMETIDO.value,
                revision_id=certificate.revision_id,
                created_by_user_id=certificate.user_id,
            )
            for assignment in self._repository.list_active_validators_for_course(
                certificate.course_id
            )
        )
        return self._prepare_operational_messages(tuple(intents))

    def _docente_decision_operational_messages(
        self,
        detail: ValidatorCertificateDetail,
        status: str,
        *,
        justification: str,
        homologated_hours: int,
        created_by_user_id: str,
    ) -> tuple[tuple[object, object], ...]:
        if status == CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO.value:
            event_type = NotificationEventType.CORRECAO_SOLICITADA
            title = "Correção solicitada"
        elif status in {
            CertificateDocenteStatus.VALIDADO.value,
            CertificateDocenteStatus.VALIDADO_PARCIAL.value,
        }:
            event_type = NotificationEventType.APROVACAO_DOCENTE_REGISTRADA
            title = "Aprovação docente registrada"
        elif status == CertificateDocenteStatus.RECUSADO.value:
            event_type = NotificationEventType.REPROVACAO_DOCENTE_REGISTRADA
            title = "Reprovação docente registrada"
        else:
            return ()
        revision_reference = detail.revision_id or detail.certificate_id
        reason_excerpt = (
            normalize_notification_excerpt(justification)
            or "Justificativa registrada."
        )
        if status == CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO.value:
            message = f"Correção solicitada: {reason_excerpt}"
        elif status == CertificateDocenteStatus.RECUSADO.value:
            message = f"Reprovação docente registrada: {reason_excerpt}"
        elif status == CertificateDocenteStatus.VALIDADO_PARCIAL.value:
            message = (
                f"Aprovação docente parcial registrada com {homologated_hours} "
                "horas homologadas. A confirmação no IdUFF ainda é aguardada."
            )
        else:
            message = (
                "Aprovação docente registrada. A confirmação no IdUFF "
                "ainda é aguardada."
            )
        return self._prepare_operational_messages(
            (
                InternalNotificationIntent(
                    event_type=event_type,
                    related_entity_type="submitted_certificate",
                    related_entity_id=detail.certificate_id,
                    course_id=detail.course_id,
                    recipient_user_id=detail.user_id,
                    title=title,
                    message=message,
                    discriminator=f"{status}:{revision_reference}",
                    event_reason=reason_excerpt,
                    academic_state=status,
                    revision_id=detail.revision_id,
                    created_by_user_id=created_by_user_id,
                ),
            )
        )

    def _institutional_operational_messages(
        self,
        *,
        certificate_id: str,
        created_by_user_id: str,
        detail_getter,
        status: str,
    ) -> tuple[tuple[object, object], ...]:
        detail = detail_getter()
        if detail is None:
            return ()
        if status != CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE.value:
            return ()
        return self._prepare_operational_messages(
            (
                InternalNotificationIntent(
                    event_type=NotificationEventType.CONFIRMACAO_ACADEMICA_REGISTRADA,
                    related_entity_type="submitted_certificate",
                    related_entity_id=certificate_id,
                    course_id=detail.course_id,
                    recipient_user_id=detail.user_id,
                    title="Situação institucional atualizada",
                    message=(
                        f"O certificado {certificate_id} passou para {status}. "
                        "A confirmação institucional permanece separada da decisão docente."
                    ),
                    discriminator=f"{status}:{detail.revision_id or certificate_id}",
                    event_reason=status,
                    academic_state=status,
                    revision_id=detail.revision_id,
                    created_by_user_id=created_by_user_id,
                ),
            )
        )

    def _prepare_operational_messages(
        self,
        intents: tuple[InternalNotificationIntent, ...],
    ) -> tuple[tuple[object, object], ...]:
        if self._operational_service is None:
            return ()
        prepared: list[PreparedOperationalMessage] = []
        for intent in intents:
            prepared.append(self._operational_service.prepare_internal_notification(intent))
            prepared.append(self._operational_service.prepare_academic_email(intent))
        return tuple((message.outbox_item, message.task) for message in prepared)

    def _drain_operational_notifications(self) -> None:
        if self._operational_service is None:
            return
        try:
            self._operational_service.run_worker_cycle(
                worker_id="sgi-api-inline-drain",
                limit=20,
            )
        except Exception:
            return

    def _load_active_curricular_context(
        self,
        profile: AcademicProfile,
    ) -> tuple[
        Course | None,
        CurriculumGrade | None,
        list[CurricularRequirement],
        list[CurricularRule],
    ]:
        course = self._repository.get_course(profile.course_id)
        grade = self._repository.get_curriculum_grade(profile.grade_id)
        if course is None or grade is None or not course.active or not grade.active:
            return course, grade, [], []
        requirements = self._repository.list_active_curricular_requirements(
            profile.grade_id
        )
        if not requirements:
            return course, grade, [], []
        rules = self._repository.list_active_curricular_rules(
            profile.grade_id,
            profile.admission_year,
        )
        return course, grade, requirements, rules

    def _available_category_options(
        self,
        profile: AcademicProfile,
        course: Course,
        grade: CurriculumGrade,
        requirements: list[CurricularRequirement],
        rules: list[CurricularRule],
    ) -> list[CertificateMetadataCategoryOption]:
        allowed_natures = {requirement.nature for requirement in requirements}
        options: list[CertificateMetadataCategoryOption] = []
        for category in self._repository.list_active_activity_categories(
            course.course_id
        ):
            if category.nature not in allowed_natures:
                continue

            category_rules = [
                rule
                for rule in rules
                if rule.active
                and rule.course_id == course.course_id
                and rule.grade_id == grade.grade_id
                and rule.nature == category.nature
                and rule.category_id == category.category_id
                and (
                    rule.admission_year_start is None
                    or rule.admission_year_start <= profile.admission_year
                )
                and (
                    rule.admission_year_end is None
                    or rule.admission_year_end >= profile.admission_year
                )
            ]
            active_subcategories = tuple(
                subcategory
                for subcategory in category.subcategories
                if subcategory.active
                and subcategory.course_id == course.course_id
                and subcategory.category_id == category.category_id
            )
            active_subtype_ids = {
                subcategory.subcategory_id for subcategory in active_subcategories
            }
            has_generic_rule = any(rule.subtype is None for rule in category_rules)
            specific_rule_subtypes = {
                rule.subtype
                for rule in category_rules
                if rule.subtype is not None and rule.subtype in active_subtype_ids
            }
            has_applicable_rule = has_generic_rule or bool(specific_rule_subtypes)

            if not has_applicable_rule:
                continue

            if has_generic_rule or (
                category.requires_manual_review and not has_applicable_rule
            ):
                available_subtype_options = tuple(
                    CertificateMetadataSubtypeOption(
                        subtype_id=subcategory.subcategory_id,
                        name=subcategory.name,
                    )
                    for subcategory in active_subcategories
                )
            else:
                available_subtype_options = tuple(
                    CertificateMetadataSubtypeOption(
                        subtype_id=subcategory.subcategory_id,
                        name=subcategory.name,
                    )
                    for subcategory in active_subcategories
                    if subcategory.subcategory_id in specific_rule_subtypes
                )
            available_subtypes = tuple(
                option.subtype_id for option in available_subtype_options
            )

            options.append(
                CertificateMetadataCategoryOption(
                    category_id=category.category_id,
                    name=category.name,
                    nature=category.nature,
                    requires_subtype=(
                        not has_generic_rule and bool(specific_rule_subtypes)
                    ),
                    subtypes=available_subtypes,
                    subtype_options=available_subtype_options,
                    description=category.description,
                    rule_text=(
                        AC_ITEMS_BY_CATEGORY[category.category_id].rule_text
                        if category.category_id in AC_ITEMS_BY_CATEGORY
                        else "Carga definida na análise docente; sem cálculo automático."
                    ),
                    calculation_unit=(
                        AC_ITEMS_BY_CATEGORY[category.category_id].calculation_unit
                        if category.category_id in AC_ITEMS_BY_CATEGORY
                        else "avaliação manual"
                    ),
                    hours_per_unit=(
                        AC_ITEMS_BY_CATEGORY[category.category_id].hours_per_unit
                        if category.category_id in AC_ITEMS_BY_CATEGORY else None
                    ),
                    semester_limit=(
                        AC_ITEMS_BY_CATEGORY[category.category_id].semester_limit
                        if category.category_id in AC_ITEMS_BY_CATEGORY else None
                    ),
                    requires_unit_count=(
                        AC_ITEMS_BY_CATEGORY[category.category_id].requires_unit_count
                        if category.category_id in AC_ITEMS_BY_CATEGORY else False
                    ),
                    manual_review=category.requires_manual_review,
                )
            )
        return options

    def _decision_category_options(
        self,
        detail: ValidatorCertificateDetail,
    ) -> list[CertificateMetadataCategoryOption]:
        profile = self._repository.get_academic_profile_by_user_id(detail.user_id)
        if profile is None:
            return []
        course = self._repository.get_course(profile.course_id)
        grade = self._repository.get_curriculum_grade(detail.grade_id)
        if course is None or grade is None:
            return []
        requirements = self._repository.list_active_curricular_requirements(
            detail.grade_id
        )
        rules = self._repository.list_active_curricular_rules(
            detail.grade_id,
            profile.admission_year,
        )
        return self._available_category_options(
            profile, course, grade, requirements, rules
        )

    def _maximum_from_persisted_rules(
        self,
        declared_hours: int,
        rules: list[CurricularRule],
        *,
        consumed_in_semester: int,
        consumed_in_category: int,
    ) -> int:
        limits = [declared_hours]
        for rule in rules:
            if rule.limit_unit != CurricularRuleLimitUnit.HOURS:
                continue
            if rule.limit_type == CurricularRuleLimitType.OCCURRENCE:
                limits.append(rule.limit_hours)
            elif rule.limit_type == CurricularRuleLimitType.SEMESTER:
                limits.append(max(rule.limit_hours - consumed_in_semester, 0))
            elif rule.limit_type == CurricularRuleLimitType.TOTAL_CATEGORY:
                limits.append(max(rule.limit_hours - consumed_in_category, 0))
        return min(limits)

    def record_denied_student_download(
        self,
        account: UserAccount,
        *,
        certificate_id: str,
    ) -> None:
        self._record_denied_student_access(
            account,
            operation="VALIDATOR_FILE_DOWNLOAD",
            requested_id=certificate_id,
            reason="PROFILE_OR_SCOPE",
        )

    def _require_student_capability(
        self,
        account: UserAccount,
        capability: Capability,
        *,
        operation: str,
        requested_id: str | None = None,
        course_id: str | None = None,
    ) -> None:
        self._ensure_student(account)
        try:
            granted_capabilities = (
                self._current_capability_repository.list_active_capabilities(account.user_id)
                if self._current_capability_repository is not None
                else frozenset()
            )
        except Exception as exc:
            raise StudentCertificateAuthorizationError(
                "Não foi possível confirmar as capacidades persistidas."
            ) from exc
        decision = decide_authorization(
            AuthorizationRequest(
                actor=account,
                required_capability=capability,
                granted_capabilities=granted_capabilities,
                course_scope_required=course_id is not None,
                resource_course_id=course_id,
                granted_course_ids=(
                    frozenset({course_id}) if course_id is not None else None
                ),
                ownership_required=True,
                resource_owner_user_id=account.user_id,
            )
        )
        if decision is AuthorizationDecision.ALLOW:
            return
        self._record_denied_student_access(
            account,
            operation=operation,
            requested_id=requested_id,
            reason="CAPABILITY_OR_SCOPE",
        )
        raise StudentCertificateAuthorizationError(
            "Conta sem autorização para esta operação de certificado."
        )

    def _record_denied_student_access(
        self,
        account: UserAccount,
        *,
        operation: str,
        requested_id: str | None,
        reason: str,
    ) -> None:
        if self._audit_service is None:
            return
        entity = (
            f";requested_id={requested_id}" if requested_id is not None else ""
        )
        try:
            self._audit_service.record_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(account.user_id),
                    action_type="STUDENT_CERTIFICATE_ACCESS_DENIED",
                    detail=(
                        f"entity=certificate{entity};operation={operation};"
                        f"result=DENIED;reason={reason}"
                    ),
                )
            )
        except Exception:
            # Audit failure must not turn a denied request into an allow.
            return

    def _ensure_student(self, account: UserAccount) -> None:
        if account.profile != UserProfile.ALUNO:
            raise InvalidCertificateMetadataError(
                "Apenas contas de aluno podem preencher metadados de certificado."
            )

    def _ensure_validator(self, account: UserAccount) -> None:
        if account.profile != UserProfile.VALIDADOR:
            raise InvalidValidatorQueueAccessError(
                "Apenas contas de validador podem acessar a fila do validador."
            )
        if not account.active:
            raise InvalidValidatorQueueAccessError(
                "Conta de validador inativa nao pode acessar a fila do validador."
            )

    def _require_validator_capability(
        self,
        account: UserAccount,
        capability: Capability,
        *,
        operation: str,
        resource_id: str,
    ) -> None:
        current_account = account
        try:
            if self._current_account_repository is not None:
                persisted = self._current_account_repository.get(account.user_id)
                if persisted is None or persisted.profile != account.profile:
                    raise InvalidValidatorQueueAccessError(
                        "Conta do validador inativa ou inconsistente."
                    )
                current_account = persisted
            if capability is not Capability.VIEW_OPERATIONAL_REPORTS or current_account.profile is not UserProfile.ADMINISTRADOR:
                self._ensure_validator(current_account)
            granted_capabilities = (
                self._current_capability_repository.list_active_capabilities(
                    current_account.user_id
                )
                if self._current_capability_repository is not None
                else frozenset()
            )
        except InvalidValidatorQueueAccessError:
            raise
        except Exception as exc:
            raise InvalidValidatorQueueAccessError(
                "Não foi possível confirmar a capacidade atual do validador."
            ) from exc
        decision = decide_authorization(
            AuthorizationRequest(
                actor=current_account,
                required_capability=capability,
                granted_capabilities=granted_capabilities,
            )
        )
        if decision is AuthorizationDecision.ALLOW:
            return
        self._record_evidence_failure(
            account,
            operation=operation,
            resource_id=resource_id,
            course_ids=(),
            reason="CAPABILITY_DENIED",
        )
        raise InvalidValidatorQueueAccessError(
            "Conta sem capacidade para acessar evidências de certificado."
        )

    def _has_validator_capability(
        self, account: UserAccount, capability: Capability
    ) -> bool:
        try:
            current_account = account
            if self._current_account_repository is not None:
                persisted = self._current_account_repository.get(account.user_id)
                if persisted is None or persisted.profile != account.profile:
                    return False
                current_account = persisted
            self._ensure_validator(current_account)
            grants = (
                self._current_capability_repository.list_active_capabilities(
                    current_account.user_id
                )
                if self._current_capability_repository is not None
                else frozenset()
            )
            return decide_authorization(
                AuthorizationRequest(
                    actor=current_account,
                    required_capability=capability,
                    granted_capabilities=grants,
                )
            ) is AuthorizationDecision.ALLOW
        except Exception:
            return False

    def _ensure_validator_has_course_scope(self, course_ids: tuple[str, ...]) -> None:
        if not course_ids:
            raise InvalidValidatorQueueAccessError(
                "Validador sem curso ativo atribuido para analisar certificados."
            )

    def _certificate_file_is_available(
        self,
        *,
        certificate_id: str,
        course_ids: tuple[str, ...],
    ) -> bool:
        file_reference = (
            self._repository.get_validator_certificate_file_by_course_ids(
                certificate_id,
                course_ids,
            )
        )
        if file_reference is None:
            return False
        try:
            verification = self._evidence_storage.verify(
                file_reference.storage_reference,
                expected_integrity=self._file_integrity(file_reference),
            )
        except EvidenceStorageError:
            return False
        return (
            verification.exists
            and verification.size_bytes == file_reference.size_bytes
        )

    @staticmethod
    def _file_integrity(
        file_reference: CertificateFileReference,
    ) -> EvidenceIntegrity | None:
        algorithm = file_reference.content_hash_algorithm
        digest = file_reference.content_hash
        if algorithm is None and digest is None:
            return None
        if algorithm is None or digest is None:
            raise CertificateEvidenceConsistencyError(
                "Metadados de integridade do arquivo estão incompletos."
            )
        return EvidenceIntegrity(algorithm=algorithm, digest=digest)

    def _record_evidence_success(
        self,
        account: UserAccount,
        *,
        operation: str,
        resource_id: str,
        course_ids: tuple[str, ...],
    ) -> None:
        if self._audit_service is None:
            raise RuntimeError("Audit service is required for evidence access.")
        correlation_id = str(uuid4())
        self._audit_service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(account.user_id),
                action_type="CERTIFICATE_EVIDENCE_ACCESSED",
                detail=(
                    f"entity=certificate;resource_id={resource_id};"
                    f"operation={operation};course_scope={','.join(course_ids)};"
                    f"result=SUCCESS;correlation_id={correlation_id}"
                ),
            )
        )

    def _record_evidence_failure(
        self,
        account: UserAccount,
        *,
        operation: str,
        resource_id: str,
        course_ids: tuple[str, ...],
        reason: str,
    ) -> None:
        if self._audit_service is None:
            return
        correlation_id = str(uuid4())
        try:
            self._audit_service.record_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(account.user_id),
                    action_type="CERTIFICATE_EVIDENCE_ACCESS_FAILED",
                    detail=(
                        f"entity=certificate;resource_id={resource_id};"
                        f"operation={operation};course_scope={','.join(course_ids)};"
                        f"result=FAILED;reason={reason};correlation_id={correlation_id}"
                    ),
                )
            )
        except Exception:
            # The original failure remains authoritative and must not become success.
            return


def _normalize_category_id(
    category_id: str | None,
    nature: CurricularRequirementNature,
) -> str:
    normalized = category_id.strip() if category_id else nature.value
    if not normalized:
        raise InvalidCertificateMetadataError("Selecione uma categoria válida.")
    if len(normalized) > 80:
        raise InvalidCertificateMetadataError(
            "Identificador da categoria deve ter no máximo 80 caracteres."
        )
    return normalized


def _normalize_validator_queue_filters(
    filters: ValidatorQueueFilters | None,
) -> ValidatorQueueFilters:
    if filters is None:
        return ValidatorQueueFilters()
    try:
        return ValidatorQueueFilters(
            student=normalize_optional_validator_queue_text_filter(
                filters.student,
                "o filtro de aluno",
            ),
            reference_semester=normalize_optional_validator_queue_reference_semester(
                filters.reference_semester,
            ),
            category_nature=filters.category_nature,
            grade=normalize_optional_validator_queue_text_filter(
                filters.grade,
                "o filtro de grade",
            ),
            docente_status=filters.docente_status,
            institutional_status=filters.institutional_status,
        )
    except InvalidValidatorQueueFilterError:
        raise
