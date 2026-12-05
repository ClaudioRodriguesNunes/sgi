from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from backend.app.domain.academic import (
    AcademicProfile,
    AcademicStatus,
    Course,
    CurriculumGrade,
    DuplicateEnrollmentError,
    InvalidAcademicProfileError,
    validate_admission_year,
    validate_current_period,
    validate_enrollment,
)
from backend.app.domain.accounts import UserAccount, UserProfile


class AcademicProfileRepository(Protocol):
    def get_academic_profile_by_user_id(self, user_id: str) -> AcademicProfile | None:
        """Return the academic profile owned by a user."""

    def save_academic_profile(self, profile: AcademicProfile) -> AcademicProfile:
        """Persist an academic profile and return the stored representation."""

    def get_course(self, course_id: str) -> Course | None:
        """Return a course by id."""

    def get_curriculum_grade(self, grade_id: str) -> CurriculumGrade | None:
        """Return a curriculum grade by id."""

    def list_active_courses_with_grades(self) -> list[tuple[Course, list[CurriculumGrade]]]:
        """Return active courses and active grades available for student binding."""

    def get_binding_for_student(self, student_user_id: str):
        """Return the additive PO-003 binding when the migration is available."""


@dataclass(frozen=True, slots=True)
class UpsertAcademicProfileCommand:
    course_id: str
    grade_id: str
    enrollment: str
    current_period: int
    academic_status: AcademicStatus
    admission_year: int


class AcademicProfileService:
    def __init__(self, repository: AcademicProfileRepository) -> None:
        self._repository = repository

    def get_profile_for_student(self, account: UserAccount) -> AcademicProfile | None:
        self._require_student_account(account)
        return self._repository.get_academic_profile_by_user_id(account.user_id)

    def upsert_profile_for_student(
        self,
        account: UserAccount,
        command: UpsertAcademicProfileCommand,
    ) -> AcademicProfile:
        self._require_student_account(account)

        binding_status_getter = getattr(
            self._repository, "get_academic_binding_status_by_user_id", None
        )
        binding_status = (
            binding_status_getter(account.user_id)
            if callable(binding_status_getter)
            else None
        )
        if binding_status is not None:
            raise InvalidAcademicProfileError(
                "O perfil acadêmico vinculado só pode mudar de Grade por migração aprovada."
            )

        course = self._repository.get_course(command.course_id)
        if course is None or not course.active:
            raise InvalidAcademicProfileError("Curso informado não está disponível.")

        grade = self._repository.get_curriculum_grade(command.grade_id)
        if grade is None:
            raise InvalidAcademicProfileError("Grade curricular informada não existe.")
        if not grade.active:
            raise InvalidAcademicProfileError("Grade curricular informada não está ativa.")
        if grade.course_id != course.course_id:
            raise InvalidAcademicProfileError(
                "A grade curricular informada não pertence ao curso selecionado."
            )
        admission_year = validate_admission_year(command.admission_year)
        if (
            grade.admission_year_start is not None
            and admission_year < grade.admission_year_start
        ) or (
            grade.admission_year_end is not None
            and admission_year > grade.admission_year_end
        ):
            raise InvalidAcademicProfileError(
                "A grade curricular não corresponde ao ano de ingresso informado."
            )

        existing_profile = self._repository.get_academic_profile_by_user_id(
            account.user_id
        )
        now = datetime.now(UTC)
        profile = AcademicProfile(
            profile_id=(
                existing_profile.profile_id
                if existing_profile is not None
                else str(uuid4())
            ),
            user_id=account.user_id,
            course_id=course.course_id,
            grade_id=grade.grade_id,
            enrollment=validate_enrollment(command.enrollment),
            current_period=validate_current_period(command.current_period),
            academic_status=AcademicStatus(command.academic_status),
            admission_year=admission_year,
            created_at=existing_profile.created_at if existing_profile is not None else now,
            updated_at=now,
        )

        try:
            return self._repository.save_academic_profile(profile)
        except DuplicateEnrollmentError:
            raise

    def list_active_courses_with_grades(
        self,
        account: UserAccount,
    ) -> list[tuple[Course, list[CurriculumGrade]]]:
        if account.profile not in {
            UserProfile.ALUNO,
            UserProfile.ADMINISTRADOR,
        }:
            raise InvalidAcademicProfileError(
                "Apenas contas de aluno ou administrador podem listar cursos ativos."
            )
        return self._repository.list_active_courses_with_grades()

    def get_course(self, course_id: str) -> Course | None:
        return self._repository.get_course(course_id)

    def get_curriculum_grade(self, grade_id: str) -> CurriculumGrade | None:
        return self._repository.get_curriculum_grade(grade_id)

    def _require_student_account(self, account: UserAccount) -> None:
        if account.profile != UserProfile.ALUNO:
            raise InvalidAcademicProfileError(
                "Apenas contas de aluno podem acessar o perfil acadêmico."
            )
