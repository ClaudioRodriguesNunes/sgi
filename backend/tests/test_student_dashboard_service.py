from __future__ import annotations

import unittest
from datetime import UTC, datetime

from backend.app.domain.academic import (
    AcademicProfile,
    AcademicStatus,
    Course,
    CurricularRequirement,
    CurricularRequirementNature,
    CurricularRule,
    CurricularRuleLimitType,
    CurricularRuleLimitUnit,
    CurriculumGrade,
)
from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.domain.certificates import (
    CertificateDocenteStatus,
    CertificateInstitutionalStatus,
    SubmittedCertificateSummary,
)
from backend.app.services.curricular_context import CurricularContextService


class FakeCurrentCapabilityRepository:
    def list_active_capabilities(self, user_id: str):
        del user_id
        return frozenset({Capability.VIEW_DASHBOARDS})


def dashboard_service(repository: "FakeDashboardRepository") -> CurricularContextService:
    return CurricularContextService(
        repository,
        current_capability_repository=FakeCurrentCapabilityRepository(),
    )


class FakeDashboardRepository:
    def __init__(
        self,
        *,
        profile: AcademicProfile | None,
        requirements: list[CurricularRequirement],
        rules: list[CurricularRule] | None = None,
        certificates: list[SubmittedCertificateSummary],
    ) -> None:
        self.profile = profile
        self.requirements = requirements
        self.rules = self._default_rules() if rules is None else rules
        self.certificates = certificates
        self.course = Course(
            course_id="curso-ciencia-computacao",
            name="Ciência da Computação",
            code="CCOMP",
            active=True,
        )
        self.grade = CurriculumGrade(
            grade_id="grade-ciencia-computacao-v0",
            course_id="curso-ciencia-computacao",
            name="Grade curricular V0",
            active=True,
        )

    def get_academic_profile_by_user_id(self, user_id: str):
        return self.profile if self.profile and self.profile.user_id == user_id else None

    def get_course(self, course_id: str):
        return self.course if course_id == self.course.course_id else None

    def get_curriculum_grade(self, grade_id: str):
        return self.grade if grade_id == self.grade.grade_id else None

    def list_active_curricular_requirements(self, grade_id: str):
        if grade_id != self.grade.grade_id:
            return []
        return self.requirements

    def list_submitted_certificates_by_user_id(self, user_id: str):
        return [
            certificate
            for certificate in self.certificates
            if certificate.course_id == self.course.course_id
        ]

    def list_active_curricular_rules(self, grade_id: str, admission_year: int):
        if grade_id != self.grade.grade_id:
            return []
        return [
            rule
            for rule in self.rules
            if (
                (rule.admission_year_start is None or rule.admission_year_start <= admission_year)
                and (rule.admission_year_end is None or rule.admission_year_end >= admission_year)
            )
        ]

    def _default_rules(self) -> list[CurricularRule]:
        return [
            self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.OCCURRENCE, 32),
            self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.SEMESTER, 32),
            self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.TOTAL_CATEGORY, 32),
        ]

    def _rule(
        self,
        nature: CurricularRequirementNature,
        limit_type: CurricularRuleLimitType,
        limit_hours: int,
        *,
        category_id: str | None = None,
        admission_year_start: int | None = None,
        admission_year_end: int | None = None,
    ) -> CurricularRule:
        return CurricularRule(
            rule_id=f"rule-{nature.value.lower()}-{limit_type.value.lower()}-{limit_hours}",
            course_id="curso-ciencia-computacao",
            grade_id="grade-ciencia-computacao-v0",
            nature=nature,
            category_id=category_id or nature.value,
            subtype=None,
            admission_year_start=admission_year_start,
            admission_year_end=admission_year_end,
            limit_type=limit_type,
            limit_hours=limit_hours,
            limit_unit=CurricularRuleLimitUnit.HOURS,
            requires_formal_proof=True,
            allows_unlisted=False,
            active=True,
        )


class StudentDashboardServiceTests(unittest.TestCase):
    def test_requirement_needs_thirty_two_hours_and_two_distinct_ac_categories(
        self,
    ) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[
                self._requirement("req-ac", CurricularRequirementNature.AC, 32),
            ],
            rules=[
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.OCCURRENCE,
                    16,
                    category_id="AC_CATEGORIA_A",
                ),
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.OCCURRENCE,
                    16,
                    category_id="AC_CATEGORIA_B",
                ),
            ],
            certificates=[
                self._certificate(
                    certificate_id="cert-a",
                    nature=CurricularRequirementNature.AC,
                    category_id="AC_CATEGORIA_A",
                    declared_hours=16,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=16,
                ),
                self._certificate(
                    certificate_id="cert-b",
                    nature=CurricularRequirementNature.AC,
                    category_id="AC_CATEGORIA_B",
                    declared_hours=16,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=16,
                ),
            ],
        )

        total = dashboard_service(repository).get_dashboard_summary_for_student(
            account
        ).totals[0]

        self.assertEqual(total.approved_hours, 32)
        self.assertEqual(total.missing_hours, 0)
        self.assertEqual(total.recognized_type_count, 2)
        self.assertTrue(total.diversity_satisfied)
        self.assertTrue(total.requirement_satisfied)

    def test_dashboard_counts_submitted_certificates_only_as_declared_hours(self) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[
                self._requirement("req-ac", CurricularRequirementNature.AC, 32),
            ],
            certificates=[
                self._certificate(
                    nature=CurricularRequirementNature.AC,
                    declared_hours=12,
                )
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual({item.nature for item in summary.totals}, {"AC"})
        self.assertEqual(ac_total.required_hours, 32)
        self.assertEqual(ac_total.declared_hours, 12)
        self.assertEqual(ac_total.approved_hours, 0)
        self.assertEqual(ac_total.awaiting_confirmation_hours, 0)
        self.assertEqual(ac_total.confirmed_hours, 0)
        self.assertEqual(ac_total.refused_hours, 0)
        self.assertEqual(ac_total.missing_hours, 32)
        self.assertEqual(
            [(item.key, item.hours) for item in ac_total.breakdown],
            [
                ("declared", 12),
                ("approved", 0),
                ("awaiting_confirmation", 0),
                ("confirmed", 0),
                ("refused", 0),
            ],
        )
        self.assertIn("não equivalem a aprovação", ac_total.breakdown[0].description)

    def test_dashboard_separates_docente_and_institutional_hour_axes(self) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[
                self._requirement("req-ac", CurricularRequirementNature.AC, 32),
            ],
            rules=[
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.OCCURRENCE, 100),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.SEMESTER, 100),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.TOTAL_CATEGORY, 100),
            ],
            certificates=[
                self._certificate(
                    certificate_id="cert-submetido",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=10,
                ),
                self._certificate(
                    certificate_id="cert-validado",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=12,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=12,
                ),
                self._certificate(
                    certificate_id="cert-aguardando",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=8,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    institutional_status=(
                        CertificateInstitutionalStatus.AGUARDANDO_CONFIRMACAO_IDUFF
                    ),
                    homologated_hours=8,
                ),
                self._certificate(
                    certificate_id="cert-confirmado",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=5,
                    docente_status=CertificateDocenteStatus.VALIDADO_PARCIAL,
                    institutional_status=(
                        CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
                    ),
                    homologated_hours=5,
                ),
                self._certificate(
                    certificate_id="cert-recusado",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=6,
                    docente_status=CertificateDocenteStatus.RECUSADO,
                ),
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.declared_hours, 41)
        self.assertEqual(ac_total.approved_hours, 25)
        self.assertEqual(ac_total.awaiting_confirmation_hours, 8)
        self.assertEqual(ac_total.confirmed_hours, 5)
        self.assertEqual(ac_total.refused_hours, 6)
        self.assertEqual(ac_total.missing_hours, 7)
        self.assertEqual(
            [(item.key, item.hours) for item in ac_total.breakdown],
            [
                ("declared", 41),
                ("approved", 25),
                ("awaiting_confirmation", 8),
                ("confirmed", 5),
                ("refused", 6),
            ],
        )

    def test_dashboard_excludes_non_valid_docente_statuses_from_valid_hours(
        self,
    ) -> None:
        account = self._student_account()
        non_valid_statuses = (
            CertificateDocenteStatus.SUBMETIDO,
            CertificateDocenteStatus.EM_ANALISE,
            CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO,
            CertificateDocenteStatus.RECUSADO,
            CertificateDocenteStatus.DUPLICADO,
            CertificateDocenteStatus.REDUNDANTE,
            CertificateDocenteStatus.ARQUIVADO,
        )
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[
                self._requirement("req-ac", CurricularRequirementNature.AC, 32),
            ],
            certificates=[
                self._certificate(
                    certificate_id=f"cert-{status.value.lower()}",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=9,
                    docente_status=status,
                    institutional_status=(
                        CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
                    ),
                    homologated_hours=9,
                )
                for status in non_valid_statuses
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.declared_hours, 63)
        self.assertEqual(ac_total.approved_hours, 0)
        self.assertEqual(ac_total.awaiting_confirmation_hours, 0)
        self.assertEqual(ac_total.confirmed_hours, 0)
        self.assertEqual(ac_total.refused_hours, 36)
        self.assertEqual(ac_total.missing_hours, 32)

    def test_dashboard_applies_occurrence_semester_and_category_limits(self) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[self._requirement("req-ac", CurricularRequirementNature.AC, 32)],
            rules=[
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.OCCURRENCE, 10),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.SEMESTER, 12),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.TOTAL_CATEGORY, 15),
            ],
            certificates=[
                self._certificate(
                    certificate_id="cert-a",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=20,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=20,
                    reference_semester="2026.1",
                ),
                self._certificate(
                    certificate_id="cert-b",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=9,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=9,
                    reference_semester="2026.1",
                ),
                self._certificate(
                    certificate_id="cert-c",
                    nature=CurricularRequirementNature.AC,
                    declared_hours=8,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    institutional_status=CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE,
                    homologated_hours=8,
                    reference_semester="2026.2",
                ),
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.declared_hours, 37)
        self.assertEqual(ac_total.approved_hours, 15)
        self.assertEqual(ac_total.awaiting_confirmation_hours, 0)
        self.assertEqual(ac_total.confirmed_hours, 3)
        self.assertEqual(ac_total.missing_hours, 17)

    def test_dashboard_applies_distinct_category_limits_within_same_nature(self) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[self._requirement("req-ac", CurricularRequirementNature.AC, 40)],
            rules=[
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.OCCURRENCE, 30, category_id="PESQUISA"),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.SEMESTER, 30, category_id="PESQUISA"),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.TOTAL_CATEGORY, 10, category_id="PESQUISA"),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.OCCURRENCE, 30, category_id="ENSINO"),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.SEMESTER, 30, category_id="ENSINO"),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.TOTAL_CATEGORY, 6, category_id="ENSINO"),
            ],
            certificates=[
                self._certificate(
                    certificate_id="cert-pesquisa",
                    nature=CurricularRequirementNature.AC,
                    category_id="PESQUISA",
                    declared_hours=20,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=20,
                    reference_semester="2026.1",
                ),
                self._certificate(
                    certificate_id="cert-ensino",
                    nature=CurricularRequirementNature.AC,
                    category_id="ENSINO",
                    declared_hours=20,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=20,
                    reference_semester="2026.1",
                ),
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.declared_hours, 40)
        self.assertEqual(ac_total.approved_hours, 16)
        self.assertEqual(ac_total.confirmed_hours, 0)
        self.assertEqual(ac_total.missing_hours, 24)

    def test_dashboard_uses_specific_subtype_rule_before_category_generic_rule(
        self,
    ) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[self._requirement("req-ac", CurricularRequirementNature.AC, 40)],
            rules=[
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.OCCURRENCE,
                    10,
                    category_id="PESQUISA",
                ),
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.OCCURRENCE,
                    4,
                    category_id="PESQUISA",
                    subtype="CURSO",
                ),
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.SEMESTER,
                    30,
                    category_id="PESQUISA",
                ),
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.TOTAL_CATEGORY,
                    30,
                    category_id="PESQUISA",
                ),
            ],
            certificates=[
                self._certificate(
                    certificate_id="cert-subtipo",
                    nature=CurricularRequirementNature.AC,
                    category_id="PESQUISA",
                    subtype="CURSO",
                    declared_hours=12,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=12,
                ),
                self._certificate(
                    certificate_id="cert-generico",
                    nature=CurricularRequirementNature.AC,
                    category_id="PESQUISA",
                    declared_hours=12,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    homologated_hours=12,
                ),
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.approved_hours, 14)

    def test_dashboard_does_not_use_rule_from_different_category_same_nature(
        self,
    ) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[self._requirement("req-ac", CurricularRequirementNature.AC, 32)],
            rules=[
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.OCCURRENCE, 30, category_id="ENSINO"),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.SEMESTER, 30, category_id="ENSINO"),
                self._rule(CurricularRequirementNature.AC, CurricularRuleLimitType.TOTAL_CATEGORY, 30, category_id="ENSINO"),
            ],
            certificates=[
                self._certificate(
                    nature=CurricularRequirementNature.AC,
                    category_id="PESQUISA",
                    declared_hours=12,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    institutional_status=CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE,
                    homologated_hours=12,
                )
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.approved_hours, 0)
        self.assertEqual(ac_total.confirmed_hours, 0)

    def test_dashboard_does_not_count_outros_without_applicable_rule(self) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[self._requirement("req-ac", CurricularRequirementNature.AC, 32)],
            rules=[],
            certificates=[
                self._certificate(
                    nature=CurricularRequirementNature.AC,
                    category_id="OUTROS_AC",
                    declared_hours=12,
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    institutional_status=CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE,
                    homologated_hours=12,
                )
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.declared_hours, 12)
        self.assertEqual(ac_total.approved_hours, 0)
        self.assertEqual(ac_total.confirmed_hours, 0)
        self.assertEqual(ac_total.missing_hours, 32)

    def test_dashboard_respects_admission_year_specific_rule_set(self) -> None:
        account = self._student_account()
        repository = FakeDashboardRepository(
            profile=self._profile(account.user_id),
            requirements=[self._requirement("req-ac", CurricularRequirementNature.AC, 32)],
            rules=[
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.OCCURRENCE,
                    4,
                    admission_year_start=2026,
                    admission_year_end=2026,
                ),
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.SEMESTER,
                    4,
                    admission_year_start=2026,
                    admission_year_end=2026,
                ),
                self._rule(
                    CurricularRequirementNature.AC,
                    CurricularRuleLimitType.TOTAL_CATEGORY,
                    4,
                    admission_year_start=2026,
                    admission_year_end=2026,
                ),
            ],
            certificates=[
                self._certificate(
                    nature=CurricularRequirementNature.AC,
                    declared_hours=12,
                    docente_status=CertificateDocenteStatus.VALIDADO_PARCIAL,
                    institutional_status=CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE,
                    homologated_hours=7,
                )
            ],
        )
        service = dashboard_service(repository)

        summary = service.get_dashboard_summary_for_student(account)

        ac_total = next(item for item in summary.totals if item.nature == "AC")
        self.assertEqual(ac_total.approved_hours, 4)
        self.assertEqual(ac_total.confirmed_hours, 4)

    def _student_account(self) -> UserAccount:
        now = datetime.now(UTC)
        return UserAccount(
            user_id="student-1",
            name="Aluno SGI",
            email="aluno@id.uff.br",
            profile=UserProfile.ALUNO,
            password_hash="hash",
            status=AccountStatus.ATIVA,
            active=True,
            created_at=now,
            updated_at=now,
        )

    def _profile(self, user_id: str) -> AcademicProfile:
        now = datetime.now(UTC)
        return AcademicProfile(
            profile_id="profile-1",
            user_id=user_id,
            course_id="curso-ciencia-computacao",
            grade_id="grade-ciencia-computacao-v0",
            enrollment="202600001",
            current_period=2,
            academic_status=AcademicStatus.ATIVO,
            admission_year=2026,
            created_at=now,
            updated_at=now,
        )

    def _requirement(
        self,
        requirement_id: str,
        nature: CurricularRequirementNature,
        required_hours: int,
    ) -> CurricularRequirement:
        return CurricularRequirement(
            requirement_id=requirement_id,
            grade_id="grade-ciencia-computacao-v0",
            nature=nature,
            required_hours=required_hours,
            mandatory=True,
            active=True,
        )

    def _certificate(
        self,
        *,
        certificate_id: str = "cert-1",
        nature: CurricularRequirementNature,
        category_id: str | None = None,
        subtype: str | None = None,
        declared_hours: int,
        docente_status: CertificateDocenteStatus = CertificateDocenteStatus.SUBMETIDO,
        institutional_status: CertificateInstitutionalStatus = (
            CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL
        ),
        homologated_hours: int = 0,
        reference_semester: str = "2026.1",
    ) -> SubmittedCertificateSummary:
        return SubmittedCertificateSummary(
            certificate_id=certificate_id,
            metadata_id="metadata-1",
            file_id="file-1",
            course_id="curso-ciencia-computacao",
            grade_id="grade-ciencia-computacao-v0",
            category_id=category_id or nature.value,
            category_nature=nature,
            subtype=subtype,
            activity_title="Semana Acadêmica",
            declared_hours=declared_hours,
            realization_month=4,
            realization_year=2026,
            reference_semester=reference_semester,
            responsible_institution="Instituto de Computação",
            proof_type="Certificado digital",
            original_filename="certificado.pdf",
            docente_status=docente_status,
            institutional_status=institutional_status,
            homologated_hours=homologated_hours,
            submitted_at=datetime.now(UTC),
        )

    def _rule(
        self,
        nature: CurricularRequirementNature,
        limit_type: CurricularRuleLimitType,
        limit_hours: int,
        *,
        category_id: str | None = None,
        subtype: str | None = None,
        admission_year_start: int | None = None,
        admission_year_end: int | None = None,
    ) -> CurricularRule:
        return CurricularRule(
            rule_id=f"rule-{nature.value.lower()}-{limit_type.value.lower()}-{limit_hours}",
            course_id="curso-ciencia-computacao",
            grade_id="grade-ciencia-computacao-v0",
            nature=nature,
            category_id=category_id or nature.value,
            subtype=subtype,
            admission_year_start=admission_year_start,
            admission_year_end=admission_year_end,
            limit_type=limit_type,
            limit_hours=limit_hours,
            limit_unit=CurricularRuleLimitUnit.HOURS,
            requires_formal_proof=True,
            allows_unlisted=False,
            active=True,
        )

if __name__ == "__main__":
    unittest.main()
