from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from backend.app.domain.academic import (
    AcademicProfile,
    AcademicStatus,
    Course,
    CurricularProgress,
    CurricularProgressStatus,
    CurricularRequirement,
    CurricularRequirementNature,
    CurricularRule,
    CurricularRuleLimitType,
    CurriculumGrade,
    InvalidAcademicProfileError,
    StudentCurricularContext,
)
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    decide_authorization,
)
from backend.app.domain.audit import AuditActor
from backend.app.domain.certificates import (
    CertificateBaseHourContribution,
    CertificateInstitutionalStatus,
    SubmittedCertificateSummary,
    calculate_certificate_base_hour_contribution,
)
from backend.app.services.audit import AuditService, RecordAuditEventCommand


class CurricularContextRepository(Protocol):
    def get_academic_profile_by_user_id(self, user_id: str) -> AcademicProfile | None:
        """Return the academic profile owned by a user."""

    def get_course(self, course_id: str) -> Course | None:
        """Return a course by id."""

    def get_curriculum_grade(self, grade_id: str) -> CurriculumGrade | None:
        """Return a curriculum grade by id."""

    def list_active_curricular_requirements(
        self,
        grade_id: str,
    ) -> list[CurricularRequirement]:
        """Return active curricular requirements associated with a grade."""

    def list_submitted_certificates_by_user_id(
        self,
        user_id: str,
    ) -> list[SubmittedCertificateSummary]:
        """Return submitted certificates owned by a user."""

    def list_active_curricular_rules(
        self,
        grade_id: str,
        admission_year: int,
    ) -> list[CurricularRule]:
        """Return active curricular rules applicable to a grade and admission year."""


class CurrentCapabilityRepository(Protocol):
    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]: ...


@dataclass(frozen=True, slots=True)
class StudentDashboardHourBreakdown:
    key: str
    label: str
    hours: int
    description: str


@dataclass(frozen=True, slots=True)
class StudentDashboardHours:
    nature: CurricularRequirementNature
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
    breakdown: tuple[StudentDashboardHourBreakdown, ...]


@dataclass(frozen=True, slots=True)
class StudentDashboardSummary:
    status: CurricularProgressStatus
    course: Course | None
    grade: CurriculumGrade | None
    academic_status: AcademicStatus | None
    admission_year: int | None
    current_period: int | None
    totals: tuple[StudentDashboardHours, ...]


class CurricularContextService:
    def __init__(
        self,
        repository: CurricularContextRepository,
        *,
        audit_service: AuditService | None = None,
        current_capability_repository: CurrentCapabilityRepository | None = None,
    ) -> None:
        self._repository = repository
        self._audit_service = audit_service
        self._current_capability_repository = current_capability_repository

    def get_context_for_student(self, account: UserAccount) -> StudentCurricularContext:
        self._require_dashboard_capability(account, operation="CURRICULAR_CONTEXT")

        profile = self._repository.get_academic_profile_by_user_id(account.user_id)
        if profile is None:
            return StudentCurricularContext(
                status=CurricularProgressStatus.SEM_PERFIL_ACADEMICO,
                course=None,
                grade=None,
                academic_status=None,
                admission_year=None,
                current_period=None,
                progress=(),
            )

        self._require_dashboard_capability(
            account,
            operation="CURRICULAR_CONTEXT",
            course_id=profile.course_id,
        )
        course = self._repository.get_course(profile.course_id)
        grade = self._repository.get_curriculum_grade(profile.grade_id)
        if course is None or not course.active or grade is None or not grade.active:
            return StudentCurricularContext(
                status=CurricularProgressStatus.SEM_REGRA_CURRICULAR,
                course=course,
                grade=grade,
                academic_status=profile.academic_status,
                admission_year=profile.admission_year,
                current_period=profile.current_period,
                progress=(),
            )

        requirements = self._repository.list_active_curricular_requirements(grade.grade_id)
        if not requirements:
            return StudentCurricularContext(
                status=CurricularProgressStatus.SEM_REGRA_CURRICULAR,
                course=course,
                grade=grade,
                academic_status=profile.academic_status,
                admission_year=profile.admission_year,
                current_period=profile.current_period,
                progress=(),
            )

        progress = tuple(
            CurricularProgress(
                nature=requirement.nature,
                required_hours=requirement.required_hours,
                computed_hours=0,
                missing_hours=requirement.required_hours,
                mandatory=requirement.mandatory,
            )
            for requirement in requirements
        )
        return StudentCurricularContext(
            status=CurricularProgressStatus.SEM_PROGRESSO,
            course=course,
            grade=grade,
            academic_status=profile.academic_status,
            admission_year=profile.admission_year,
            current_period=profile.current_period,
            progress=progress,
        )

    def get_dashboard_summary_for_student(
        self,
        account: UserAccount,
    ) -> StudentDashboardSummary:
        context = self.get_context_for_student(account)
        if not context.progress:
            return StudentDashboardSummary(
                status=context.status,
                course=context.course,
                grade=context.grade,
                academic_status=context.academic_status,
                admission_year=context.admission_year,
                current_period=context.current_period,
                totals=(),
            )

        certificates = self._repository.list_submitted_certificates_by_user_id(
            account.user_id
        )
        rules = self._repository.list_active_curricular_rules(
            context.grade.grade_id,
            context.admission_year or 0,
        )
        totals = tuple(
            self._dashboard_hours_for_requirement(requirement, certificates, rules)
            for requirement in context.progress
        )
        return StudentDashboardSummary(
            status=context.status,
            course=context.course,
            grade=context.grade,
            academic_status=context.academic_status,
            admission_year=context.admission_year,
            current_period=context.current_period,
            totals=totals,
        )

    def _require_student_account(self, account: UserAccount) -> None:
        if account.profile != UserProfile.ALUNO:
            raise InvalidAcademicProfileError(
                "Apenas contas de aluno podem acessar o contexto curricular."
            )

    def _require_dashboard_capability(
        self,
        account: UserAccount,
        *,
        operation: str,
        course_id: str | None = None,
    ) -> None:
        self._require_student_account(account)
        try:
            grants = (
                self._current_capability_repository.list_active_capabilities(account.user_id)
                if self._current_capability_repository is not None
                else frozenset()
            )
        except Exception as exc:
            raise InvalidAcademicProfileError(
                "Não foi possível confirmar as capacidades persistidas."
            ) from exc
        decision = decide_authorization(
            AuthorizationRequest(
                actor=account,
                required_capability=Capability.VIEW_DASHBOARDS,
                granted_capabilities=grants,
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
        if self._audit_service is not None:
            try:
                self._audit_service.record_event(
                    RecordAuditEventCommand(
                        actor=AuditActor.user(account.user_id),
                        action_type="STUDENT_ACADEMIC_ACCESS_DENIED",
                        detail=(
                            "entity=academic_data;"
                            f"operation={operation};result=DENIED;"
                            "reason=CAPABILITY_OR_SCOPE"
                        ),
                    )
                )
            except Exception:
                pass
        raise InvalidAcademicProfileError(
            "Conta sem autorização para consultar dados acadêmicos próprios."
        )

    def _dashboard_hours_for_requirement(
        self,
        requirement: CurricularProgress,
        certificates: list[SubmittedCertificateSummary],
        rules: list[CurricularRule],
    ) -> StudentDashboardHours:
        matching_certificates = [
            certificate
            for certificate in certificates
            if certificate.category_nature == requirement.nature
        ]
        base_contributions = {
            certificate.certificate_id: calculate_certificate_base_hour_contribution(
                docente_status=certificate.docente_status,
                institutional_status=certificate.institutional_status,
                declared_hours=certificate.declared_hours,
                homologated_hours=certificate.homologated_hours,
            )
            for certificate in matching_certificates
        }
        declared_hours = sum(
            contribution.declared_hours for contribution in base_contributions.values()
        )
        refused_hours = sum(
            contribution.refused_hours for contribution in base_contributions.values()
        )
        applicable_rules = [
            rule for rule in rules if rule.nature == requirement.nature and rule.active
        ]
        capped_hours_by_certificate = _apply_curricular_rules(
            certificates=matching_certificates,
            base_contributions=base_contributions,
            rules=applicable_rules,
        )
        approved_hours = sum(capped_hours_by_certificate.values())
        awaiting_confirmation_hours = sum(
            capped_hours_by_certificate[certificate.certificate_id]
            for certificate in matching_certificates
            if certificate.institutional_status
            in {
                CertificateInstitutionalStatus.ENCAMINHADO_PARA_TRAMITACAO,
                CertificateInstitutionalStatus.AGUARDANDO_CONFIRMACAO_IDUFF,
            }
        )
        confirmed_hours = sum(
            capped_hours_by_certificate[certificate.certificate_id]
            for certificate in matching_certificates
            if certificate.institutional_status
            == CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
        )
        recognized_type_count = len(
            {
                certificate.category_id
                for certificate in matching_certificates
                if capped_hours_by_certificate.get(certificate.certificate_id, 0) > 0
            }
        )
        diversity_satisfied = recognized_type_count >= 2
        missing_hours = max(requirement.required_hours - approved_hours, 0)
        return StudentDashboardHours(
            nature=requirement.nature,
            required_hours=requirement.required_hours,
            declared_hours=declared_hours,
            approved_hours=approved_hours,
            awaiting_confirmation_hours=awaiting_confirmation_hours,
            confirmed_hours=confirmed_hours,
            refused_hours=refused_hours,
            missing_hours=missing_hours,
            recognized_type_count=recognized_type_count,
            diversity_satisfied=diversity_satisfied,
            requirement_satisfied=(missing_hours == 0 and diversity_satisfied),
            mandatory=requirement.mandatory,
            breakdown=_dashboard_hours_breakdown(
                declared_hours=declared_hours,
                approved_hours=approved_hours,
                awaiting_confirmation_hours=awaiting_confirmation_hours,
                confirmed_hours=confirmed_hours,
                refused_hours=refused_hours,
            ),
        )


def _apply_curricular_rules(
    *,
    certificates: list[SubmittedCertificateSummary],
    base_contributions: dict[str, CertificateBaseHourContribution],
    rules: list[CurricularRule],
) -> dict[str, int]:
    if not certificates:
        return {}

    ordered_certificates = sorted(
        certificates,
        key=lambda certificate: (
            certificate.reference_semester,
            certificate.submitted_at,
            certificate.certificate_id,
        ),
    )
    governed_category_ids = {rule.category_id for rule in rules if rule.active}
    capped_hours_by_certificate = {
        certificate.certificate_id: (
            min(
                _approved_hours(base_contributions, certificate.certificate_id),
                _occurrence_limit_for_certificate(certificate, rules),
            )
            if certificate.category_id in governed_category_ids
            or certificate.category_id.endswith("_NAO_PREVISTA")
            else 0
        )
        for certificate in ordered_certificates
    }
    _apply_semester_limits(
        ordered_certificates,
        capped_hours_by_certificate,
        rules,
    )
    _apply_total_category_limits(
        ordered_certificates,
        capped_hours_by_certificate,
        rules,
    )
    return capped_hours_by_certificate


def _approved_hours(
    base_contributions: dict[str, CertificateBaseHourContribution],
    certificate_id: str,
) -> int:
    contribution = base_contributions[certificate_id]
    return contribution.approved_hours


def _occurrence_limit_for_certificate(
    certificate: SubmittedCertificateSummary,
    rules: list[CurricularRule],
) -> int:
    limit = _rule_limit_for_certificate(
        certificate,
        rules,
        CurricularRuleLimitType.OCCURRENCE,
    )
    return limit if limit is not None else certificate.declared_hours


def _apply_semester_limits(
    certificates: list[SubmittedCertificateSummary],
    capped_hours_by_certificate: dict[str, int],
    rules: list[CurricularRule],
) -> None:
    semester_categories = sorted(
        {
            (certificate.reference_semester, certificate.category_id)
            for certificate in certificates
        }
    )
    for semester, category_id in semester_categories:
        semester_certificates = [
            certificate
            for certificate in certificates
            if certificate.reference_semester == semester
            and certificate.category_id == category_id
        ]
        available = _shared_limit_for_group(
            semester_certificates,
            rules,
            CurricularRuleLimitType.SEMESTER,
        )
        if available is None:
            continue
        remaining = available
        for certificate in semester_certificates:
            current = capped_hours_by_certificate[certificate.certificate_id]
            allowed = min(current, remaining)
            capped_hours_by_certificate[certificate.certificate_id] = allowed
            remaining = max(remaining - allowed, 0)


def _apply_total_category_limits(
    certificates: list[SubmittedCertificateSummary],
    capped_hours_by_certificate: dict[str, int],
    rules: list[CurricularRule],
) -> None:
    category_ids = sorted({certificate.category_id for certificate in certificates})
    for category_id in category_ids:
        category_certificates = [
            certificate
            for certificate in certificates
            if certificate.category_id == category_id
        ]
        available = _shared_limit_for_group(
            category_certificates,
            rules,
            CurricularRuleLimitType.TOTAL_CATEGORY,
        )
        if available is None:
            continue
        remaining = available
        for certificate in category_certificates:
            current = capped_hours_by_certificate[certificate.certificate_id]
            allowed = min(current, remaining)
            capped_hours_by_certificate[certificate.certificate_id] = allowed
            remaining = max(remaining - allowed, 0)


def _shared_limit_for_group(
    certificates: list[SubmittedCertificateSummary],
    rules: list[CurricularRule],
    limit_type: CurricularRuleLimitType,
) -> int | None:
    limits = [
        limit
        for certificate in certificates
        for limit in [_rule_limit_for_certificate(certificate, rules, limit_type)]
        if limit is not None
    ]
    if not limits:
        return None
    return min(limits)


def _rule_limit_for_certificate(
    certificate: SubmittedCertificateSummary,
    rules: list[CurricularRule],
    limit_type: CurricularRuleLimitType,
) -> int | None:
    specific_rules = [
        rule
        for rule in rules
        if rule.limit_type == limit_type
        and rule.category_id == certificate.category_id
        and rule.subtype == certificate.subtype
    ]
    if specific_rules:
        return min(rule.limit_hours for rule in specific_rules)
    generic_rules = [
        rule
        for rule in rules
        if rule.limit_type == limit_type
        and rule.category_id == certificate.category_id
        and rule.subtype is None
    ]
    if generic_rules:
        return min(rule.limit_hours for rule in generic_rules)
    return None


def _dashboard_hours_breakdown(
    *,
    declared_hours: int,
    approved_hours: int,
    awaiting_confirmation_hours: int,
    confirmed_hours: int,
    refused_hours: int,
) -> tuple[StudentDashboardHourBreakdown, ...]:
    return (
        StudentDashboardHourBreakdown(
            key="declared",
            label="Declaradas",
            hours=declared_hours,
            description=(
                "Certificados submetidos pelo aluno; ainda não equivalem a aprovação."
            ),
        ),
        StudentDashboardHourBreakdown(
            key="approved",
            label="Aprovadas",
            hours=approved_hours,
            description=(
                "Horas homologadas no eixo docente; ainda não equivalem a "
                "confirmação acadêmica."
            ),
        ),
        StudentDashboardHourBreakdown(
            key="awaiting_confirmation",
            label="Aguardando confirmação institucional",
            hours=awaiting_confirmation_hours,
            description=(
                "Horas aprovadas pela professora e ainda pendentes de confirmação "
                "no IdUFF."
            ),
        ),
        StudentDashboardHourBreakdown(
            key="confirmed",
            label="Confirmadas academicamente",
            hours=confirmed_hours,
            description="Horas confirmadas no registro institucional.",
        ),
        StudentDashboardHourBreakdown(
            key="refused",
            label="Recusadas",
            hours=refused_hours,
            description="Horas recusadas e não contabilizadas como cumprimento.",
        ),
    )
