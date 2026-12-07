from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Protocol

from backend.app.domain.academic import (
    AcademicCatalogHistoryEntry,
    AcademicCatalogState,
    ActivityCategory,
    ActivitySubcategory,
    Course,
    CurricularRequirementNature,
    CurricularRule,
    CurricularRuleLimitType,
    CurricularRuleLimitUnit,
    CurriculumGrade,
    CurriculumGradeSuccession,
    CurriculumGradeSuccessionEvent,
    GradeSuccessionState,
    CurricularRequirement,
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
from backend.app.infrastructure.repositories import UserAccountRepository
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.privilege_administration import PrivilegeRepository


class AcademicCatalogError(ValueError):
    """Base error for draft academic catalog administration."""


class AcademicCatalogPermissionError(AcademicCatalogError):
    """Raised when the current persisted authority is insufficient."""


class AcademicCatalogNotFoundError(AcademicCatalogError):
    """Raised when a scoped catalog entity does not exist."""


class AcademicCatalogConflictError(AcademicCatalogError):
    """Raised for uniqueness or optimistic concurrency conflicts."""


class AcademicGradeSuccessionUniquenessError(AcademicCatalogError):
    """Raised when an identical grade succession already exists."""


class AcademicGradeSuccessionDomainConflictError(AcademicCatalogError):
    """Raised when a succession violates an institutional graph rule."""


class InvalidAcademicCatalogError(AcademicCatalogError):
    """Raised when a structured catalog command is invalid."""


@dataclass(frozen=True, slots=True)
class CourseCommand:
    name: str
    code: str


@dataclass(frozen=True, slots=True)
class GradeCommand:
    name: str
    admission_year_start: int | None = None
    admission_year_end: int | None = None


@dataclass(frozen=True, slots=True)
class GradeSuccessionCommand:
    target_grade_id: str
    effective_from: date
    effective_to: date | None
    source_reference: str


@dataclass(frozen=True, slots=True)
class GradeSuccessionTransitionCommand:
    succession_id: str
    expected_state_version: int
    justification: str | None = None


@dataclass(frozen=True, slots=True)
class CategoryCommand:
    name: str
    description: str | None = None
    requires_manual_review: bool = False
    nature: CurricularRequirementNature = CurricularRequirementNature.AC


@dataclass(frozen=True, slots=True)
class SubcategoryCommand:
    name: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class RuleCommand:
    category_id: str
    subcategory_id: str | None
    limit_type: CurricularRuleLimitType
    limit_value: int
    limit_unit: CurricularRuleLimitUnit
    admission_year_start: int | None = None
    admission_year_end: int | None = None
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    requires_formal_proof: bool = True
    requires_manual_review: bool = False
    allows_unlisted: bool = False


@dataclass(frozen=True, slots=True)
class RequirementCommand:
    required_hours: int
    mandatory: bool = True
    nature: CurricularRequirementNature = CurricularRequirementNature.AC


class AcademicCatalogRepository(Protocol):
    def list_courses(self) -> list[Course]: ...

    def get_course(self, course_id: str) -> Course | None: ...

    def create_course(
        self, *, actor_user_id: str, command: CourseCommand, audit_event: AuditEvent
    ) -> Course: ...

    def update_course(
        self,
        *,
        course_id: str,
        actor_user_id: str,
        expected_version: int,
        command: CourseCommand | None,
        inactivate: bool,
        audit_event: AuditEvent,
    ) -> Course | None: ...

    def activate_course(
        self,
        *,
        course_id: str,
        actor_user_id: str,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> Course | None: ...

    def list_grades(self, course_id: str) -> list[CurriculumGrade]: ...

    def get_grade(self, course_id: str, grade_id: str) -> CurriculumGrade | None: ...

    def list_grade_successions(
        self, *, course_id: str, source_grade_id: str
    ) -> list[CurriculumGradeSuccession]: ...

    def get_grade_succession(
        self, *, course_id: str, source_grade_id: str, succession_id: str
    ) -> CurriculumGradeSuccession | None: ...

    def create_grade_succession(
        self,
        *,
        course_id: str,
        source_grade_id: str,
        command: GradeSuccessionCommand,
        actor_user_id: str,
        audit_event: AuditEvent,
    ) -> CurriculumGradeSuccession: ...

    def update_grade_succession(
        self,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        command: GradeSuccessionCommand,
        actor_user_id: str,
        expected_state_version: int,
        audit_event: AuditEvent,
    ) -> CurriculumGradeSuccession | None: ...

    def transition_grade_succession(
        self,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        actor_user_id: str,
        transition: str,
        expected_state_version: int,
        audit_event: AuditEvent,
    ) -> CurriculumGradeSuccession | None: ...

    def list_grade_succession_events(
        self, *, course_id: str, source_grade_id: str, succession_id: str
    ) -> list[CurriculumGradeSuccessionEvent]: ...

    def create_grade(
        self,
        *,
        course_id: str,
        actor_user_id: str,
        command: GradeCommand,
        audit_event: AuditEvent,
    ) -> CurriculumGrade: ...

    def update_grade(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        expected_version: int,
        command: GradeCommand | None,
        inactivate: bool,
        audit_event: AuditEvent,
    ) -> CurriculumGrade | None: ...

    def list_categories(self, course_id: str, grade_id: str) -> list[ActivityCategory]: ...

    def get_category(
        self, course_id: str, grade_id: str, category_id: str
    ) -> ActivityCategory | None: ...

    def create_category(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        command: CategoryCommand,
        audit_event: AuditEvent,
    ) -> ActivityCategory: ...

    def update_category(
        self,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        actor_user_id: str,
        expected_version: int,
        command: CategoryCommand | None,
        inactivate: bool,
        audit_event: AuditEvent,
        activate: bool = False,
    ) -> ActivityCategory | None: ...

    def get_subcategory(
        self,
        course_id: str,
        grade_id: str,
        category_id: str,
        subcategory_id: str,
    ) -> ActivitySubcategory | None: ...

    def create_subcategory(
        self,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        actor_user_id: str,
        command: SubcategoryCommand,
        audit_event: AuditEvent,
    ) -> ActivitySubcategory: ...

    def update_subcategory(
        self,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        subcategory_id: str,
        actor_user_id: str,
        expected_version: int,
        command: SubcategoryCommand | None,
        inactivate: bool,
        audit_event: AuditEvent,
        activate: bool = False,
    ) -> ActivitySubcategory | None: ...

    def list_rules(self, course_id: str, grade_id: str) -> list[CurricularRule]: ...

    def list_requirements(self, grade_id: str) -> list[CurricularRequirement]: ...

    def get_requirement(
        self, grade_id: str, requirement_id: str
    ) -> CurricularRequirement | None: ...

    def create_requirement(
        self,
        *,
        grade_id: str,
        actor_user_id: str,
        command: RequirementCommand,
        audit_event: AuditEvent,
    ) -> CurricularRequirement: ...

    def set_requirement_active(
        self,
        *,
        grade_id: str,
        requirement_id: str,
        actor_user_id: str,
        active: bool,
        audit_event: AuditEvent,
    ) -> CurricularRequirement | None: ...

    def get_rule(self, course_id: str, grade_id: str, rule_id: str) -> CurricularRule | None: ...

    def create_rule(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        command: RuleCommand,
        audit_event: AuditEvent,
    ) -> CurricularRule: ...

    def update_rule(
        self,
        *,
        course_id: str,
        grade_id: str,
        rule_id: str,
        actor_user_id: str,
        expected_version: int,
        command: RuleCommand | None,
        inactivate: bool,
        audit_event: AuditEvent,
        activate: bool = False,
    ) -> CurricularRule | None: ...

    def get_validator_course_assignment(
        self, *, user_id: str, course_id: str
    ) -> ValidatorCourseAssignment | None: ...

    def list_history(
        self, *, entity_type: str, entity_id: str, course_id: str | None = None
    ) -> list[AcademicCatalogHistoryEntry]: ...


class AcademicCatalogService:
    def __init__(
        self,
        *,
        repository: AcademicCatalogRepository,
        account_repository: UserAccountRepository,
        privilege_repository: PrivilegeRepository,
        audit_service: AuditService,
    ) -> None:
        self._repository = repository
        self._account_repository = account_repository
        self._privilege_repository = privilege_repository
        self._audit_service = audit_service

    def list_courses(self, actor: UserAccount) -> list[Course]:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return self._repository.list_courses()
        if persisted.profile is UserProfile.VALIDADOR:
            return [
                course
                for course in self._repository.list_courses()
                if course.active
                and self._validator_has_current_assignment(persisted, course.course_id)
            ]
        raise AcademicCatalogPermissionError(
            "Perfil sem autorização para consultar a estrutura acadêmica."
        )

    def create_course(self, actor: UserAccount, command: CourseCommand) -> Course:
        persisted = self._require_course_manager(actor)
        normalized = self._validate_course(command)
        return self._repository.create_course(
            actor_user_id=persisted.user_id,
            command=normalized,
            audit_event=self._audit(
                persisted, "ACADEMIC_COURSE_CREATED", "course", None, "CREATED"
            ),
        )

    def update_course(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        expected_version: int,
        command: CourseCommand | None = None,
        inactivate: bool = False,
    ) -> Course:
        persisted = self._require_course_manager(actor)
        self._require_version(expected_version)
        self._require_course(course_id)
        normalized = self._validate_course(command) if command is not None else None
        updated = self._repository.update_course(
            course_id=course_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=normalized,
            inactivate=inactivate,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_COURSE_INACTIVATED" if inactivate else "ACADEMIC_COURSE_UPDATED",
                "course",
                course_id,
                "INACTIVATED" if inactivate else "UPDATED",
                course_id=course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(
                persisted, "COURSE", course_id, expected_version, course_id
            )
        return updated

    def activate_category(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        expected_version: int,
    ) -> ActivityCategory:
        persisted = self._require_structural_activator(actor, course_id)
        self._require_version(expected_version)
        category = self._require_category(course_id, grade_id, category_id)
        self._require_draft_for_activation(category, "categoria")
        updated = self._repository.update_category(
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=None,
            inactivate=False,
            activate=True,
            audit_event=self._audit(
                persisted, "ACADEMIC_CATEGORY_ACTIVATED", "category", category_id,
                "ACTIVATED", course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(persisted, "CATEGORY", category_id, expected_version, course_id)
        return updated

    def list_grade_successions(
        self, actor: UserAccount, *, course_id: str, source_grade_id: str
    ) -> list[CurriculumGradeSuccession]:
        self._require_succession_writer(actor, course_id)
        self._require_grade(course_id, source_grade_id)
        return self._repository.list_grade_successions(
            course_id=course_id, source_grade_id=source_grade_id
        )

    def list_grade_succession_options(
        self, actor: UserAccount, *, course_id: str, source_grade_id: str
    ) -> list[CurriculumGrade]:
        self._require_succession_writer(actor, course_id)
        self._require_grade(course_id, source_grade_id)
        configured_target_ids = {
            item.target_grade_id
            for item in self._repository.list_grade_successions(
                course_id=course_id, source_grade_id=source_grade_id
            )
        }
        return [
            grade
            for grade in self._repository.list_grades(course_id)
            if grade.grade_id != source_grade_id
            and grade.grade_id not in configured_target_ids
            and grade.active
            and grade.administrative_status is AcademicCatalogState.ACTIVE
        ]

    def create_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        command: GradeSuccessionCommand,
    ) -> CurriculumGradeSuccession:
        persisted = self._require_succession_writer(actor, course_id)
        self._require_course(course_id)
        self._require_grade(course_id, source_grade_id)
        target_grade_id = command.target_grade_id.strip()
        if not target_grade_id:
            raise InvalidAcademicCatalogError("Informe a Grade de destino.")
        target = self._require_grade(course_id, target_grade_id)
        if source_grade_id == target_grade_id:
            raise AcademicGradeSuccessionDomainConflictError(
                "A Grade de origem e a Grade de destino devem ser diferentes."
            )
        if not target.active or target.administrative_status is not AcademicCatalogState.ACTIVE:
            raise AcademicGradeSuccessionDomainConflictError(
                "A Grade de destino precisa estar ativa e aprovada."
            )
        if command.effective_to is not None and command.effective_from > command.effective_to:
            raise InvalidAcademicCatalogError(
                "O início da vigência deve preceder ou coincidir com o fim."
            )
        source_reference = _required_text(
            command.source_reference,
            "a referência institucional",
            240,
        )
        normalized = GradeSuccessionCommand(
            target_grade_id=target_grade_id,
            effective_from=command.effective_from,
            effective_to=command.effective_to,
            source_reference=source_reference,
        )
        return self._repository.create_grade_succession(
            course_id=course_id,
            source_grade_id=source_grade_id,
            command=normalized,
            actor_user_id=persisted.user_id,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_GRADE_SUCCESSION_CREATED",
                "grade_succession",
                None,
                "CREATED",
                course_id,
            ),
        )

    def update_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        command: GradeSuccessionCommand,
        expected_state_version: int,
    ) -> CurriculumGradeSuccession:
        persisted = self._require_succession_writer(actor, course_id)
        self._require_course(course_id)
        self._require_grade(course_id, source_grade_id)
        if expected_state_version < 1:
            raise InvalidAcademicCatalogError("A versão de estado da sucessão é inválida.")
        current = self._repository.get_grade_succession(
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
        )
        if current is None:
            raise AcademicCatalogConflictError(
                "A sucessão não pertence ao curso/Grade informados ou não existe."
            )
        if current.target_grade_id != command.target_grade_id.strip():
            raise AcademicGradeSuccessionDomainConflictError(
                "A identidade origem/destino da sucessão não pode ser alterada em preparação."
            )
        if current.state is not GradeSuccessionState.PREPARATION:
            raise AcademicCatalogConflictError(
                "Somente sucessões em PREPARATION podem ser configuradas."
            )
        target = self._require_grade(course_id, current.target_grade_id)
        if not target.active or target.administrative_status is not AcademicCatalogState.ACTIVE:
            raise AcademicGradeSuccessionDomainConflictError(
                "A Grade de destino precisa estar ativa e aprovada."
            )
        if command.effective_to is not None and command.effective_from > command.effective_to:
            raise InvalidAcademicCatalogError(
                "O início da vigência deve preceder ou coincidir com o fim."
            )
        normalized = GradeSuccessionCommand(
            target_grade_id=current.target_grade_id,
            effective_from=command.effective_from,
            effective_to=command.effective_to,
            source_reference=_required_text(
                command.source_reference, "a referência institucional", 240
            ),
        )
        updated = self._repository.update_grade_succession(
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
            command=normalized,
            actor_user_id=persisted.user_id,
            expected_state_version=expected_state_version,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_GRADE_SUCCESSION_CONFIGURED",
                "grade_succession",
                succession_id,
                "CONFIGURED",
                course_id,
            ),
        )
        if updated is None:
            raise AcademicCatalogConflictError(
                "A sucessão foi alterada por outra operação ou não pertence ao curso informado."
            )
        return updated

    def list_grade_succession_events(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
    ) -> list[CurriculumGradeSuccessionEvent]:
        self._require_succession_writer(actor, course_id)
        self._require_grade(course_id, source_grade_id)
        return self._repository.list_grade_succession_events(
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
        )

    def submit_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        expected_state_version: int,
    ) -> CurriculumGradeSuccession:
        persisted = self._require_succession_writer(actor, course_id)
        return self._transition_grade_succession(
            persisted,
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
            transition="SUBMIT",
            expected_state_version=expected_state_version,
        )

    def approve_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        expected_state_version: int,
    ) -> CurriculumGradeSuccession:
        persisted = self._require_succession_approver(actor, course_id)
        return self._transition_grade_succession(
            persisted,
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
            transition="APPROVE",
            expected_state_version=expected_state_version,
        )

    def activate_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        expected_state_version: int,
    ) -> CurriculumGradeSuccession:
        persisted = self._require_succession_activator(actor, course_id)
        return self._transition_grade_succession(
            persisted,
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
            transition="ACTIVATE",
            expected_state_version=expected_state_version,
        )

    def can_activate_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
    ) -> bool:
        """Return persisted activation authorization for read-only consumers."""
        try:
            persisted = self._account_repository.get(actor.user_id)
            if (
                persisted is None
                or persisted.user_id != actor.user_id
                or persisted.profile != actor.profile
                or not persisted.active
                or persisted.profile is not UserProfile.VALIDADOR
            ):
                return False
            course = self._repository.get_course(course_id)
            assignment = self._repository.get_validator_course_assignment(
                user_id=persisted.user_id,
                course_id=course_id,
            )
            if (
                course is None
                or not course.active
                or not self._assignment_is_current(assignment, datetime.now(UTC))
            ):
                return False
            grants = self._privilege_repository.list_active_capabilities(
                persisted.user_id
            )
            granted_course_ids = frozenset({course_id})
            return all(
                decide_authorization(
                    AuthorizationRequest(
                        actor=persisted,
                        required_capability=capability,
                        granted_capabilities=grants,
                        course_scope_required=True,
                        resource_course_id=course_id,
                        granted_course_ids=granted_course_ids,
                    )
                )
                is AuthorizationDecision.ALLOW
                for capability in (
                    Capability.VALIDATE_CERTIFICATES,
                    Capability.MANAGE_COURSES_AND_GRADES,
                    Capability.PUBLISH_COURSE_RULES,
                )
            )
        except Exception:
            return False

    def remove_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        expected_state_version: int,
    ) -> CurriculumGradeSuccession:
        persisted = self._require_succession_remover(actor, course_id)
        return self._transition_grade_succession(
            persisted,
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
            transition="REMOVE",
            expected_state_version=expected_state_version,
        )

    def inactivate_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        expected_state_version: int,
    ) -> CurriculumGradeSuccession:
        persisted = self._require_succession_writer(actor, course_id)
        return self._transition_grade_succession(
            persisted,
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
            transition="INACTIVATE",
            expected_state_version=expected_state_version,
        )

    def _transition_grade_succession(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        source_grade_id: str,
        succession_id: str,
        transition: str,
        expected_state_version: int,
    ) -> CurriculumGradeSuccession:
        if expected_state_version < 1:
            raise InvalidAcademicCatalogError("A versão de estado da sucessão é inválida.")
        updated = self._repository.transition_grade_succession(
            course_id=course_id,
            source_grade_id=source_grade_id,
            succession_id=succession_id,
            actor_user_id=actor.user_id,
            transition=transition,
            expected_state_version=expected_state_version,
            audit_event=self._audit(
                actor,
                f"ACADEMIC_GRADE_SUCCESSION_{transition}",
                "grade_succession",
                succession_id,
                transition,
                course_id,
            ),
        )
        if updated is None:
            raise AcademicCatalogConflictError(
                "A sucessão foi alterada por outra operação ou não pertence ao curso informado."
            )
        return updated

    def _require_succession_writer(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
            return persisted
        if persisted.profile is UserProfile.VALIDADOR:
            self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
            self._require_validator_succession_scope(persisted, course_id)
            return persisted
        raise AcademicCatalogPermissionError("Perfil sem autorização para sucessão institucional.")

    def _require_succession_approver(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
            self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES)
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            raise AcademicCatalogPermissionError(
                "A aprovação desta sucessão exige administrador ou Professor Validador delegado."
            )
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES)
        self._require_validator_succession_scope(persisted, course_id)
        return persisted

    def _require_succession_activator(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is not UserProfile.VALIDADOR:
            self._record_denial(
                persisted,
                Capability.PUBLISH_COURSE_RULES,
                "PROFILE_NOT_ELIGIBLE",
                course_id,
            )
            raise AcademicCatalogPermissionError(
                "A ativação material desta sucessão é exclusiva do Professor Validador delegado."
            )
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES)
        self._require_validator_succession_scope(persisted, course_id)
        return persisted

    def _require_succession_remover(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is not UserProfile.VALIDADOR:
            raise AcademicCatalogPermissionError(
                "A remoção desta sucessão é exclusiva do Professor Validador delegado."
            )
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES)
        self._require_validator_succession_scope(persisted, course_id)
        return persisted

    def _require_validator_succession_scope(self, actor: UserAccount, course_id: str) -> None:
        self._require_capability(actor, Capability.VALIDATE_CERTIFICATES)
        course = self._require_course(course_id)
        assignment = self._repository.get_validator_course_assignment(
            user_id=actor.user_id, course_id=course_id
        )
        now = datetime.now(UTC)
        if not course.active or not self._assignment_is_current(assignment, now):
            raise AcademicCatalogPermissionError("Validador sem delegação ativa para este curso.")

    def activate_course(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        expected_version: int,
    ) -> Course:
        """Activate the Course administratively without approving pedagogy."""
        persisted = self._require_course_manager(actor)
        self._require_version(expected_version)
        course = self._require_course(course_id)
        if course.created_by != persisted.user_id:
            self._record_denial(
                persisted,
                Capability.MANAGE_COURSES_AND_GRADES,
                "COURSE_CREATOR_APPROVAL_REQUIRED",
                course_id,
            )
            raise AcademicCatalogPermissionError(
                "A aprovação/ativação do curso é exclusiva do administrador que o criou."
            )
        activated = self._repository.activate_course(
            course_id=course_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_COURSE_ACTIVATED",
                "course",
                course_id,
                "ACTIVATED",
                course_id=course_id,
            ),
        )
        if activated is None:
            self._raise_missing_or_conflict(
                persisted, "COURSE", course_id, expected_version, course_id
            )
        return activated

    def list_grades(self, actor: UserAccount, *, course_id: str) -> list[CurriculumGrade]:
        self._require_structure_manager(actor, course_id)
        self._require_course(course_id)
        return self._repository.list_grades(course_id)

    def list_validator_grades(
        self, actor: UserAccount, *, course_id: str
    ) -> list[CurriculumGrade]:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        self._require_validator_succession_scope(persisted, course_id)
        return self._repository.list_grades(course_id)

    def create_grade(
        self, actor: UserAccount, *, course_id: str, command: GradeCommand
    ) -> CurriculumGrade:
        persisted = self._require_structure_manager(actor, course_id)
        self._require_course(course_id)
        normalized = self._validate_grade(command)
        return self._repository.create_grade(
            course_id=course_id,
            actor_user_id=persisted.user_id,
            command=normalized,
            audit_event=self._audit(
                persisted, "ACADEMIC_GRADE_CREATED", "grade", None, "CREATED", course_id
            ),
        )

    def update_grade(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        expected_version: int,
        command: GradeCommand | None = None,
        inactivate: bool = False,
    ) -> CurriculumGrade:
        persisted = self._require_structure_manager(actor, course_id)
        self._require_version(expected_version)
        self._require_grade(course_id, grade_id)
        normalized = self._validate_grade(command) if command is not None else None
        updated = self._repository.update_grade(
            course_id=course_id,
            grade_id=grade_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=normalized,
            inactivate=inactivate,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_GRADE_INACTIVATED" if inactivate else "ACADEMIC_GRADE_UPDATED",
                "grade",
                grade_id,
                "INACTIVATED" if inactivate else "UPDATED",
                course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(
                persisted, "GRADE", grade_id, expected_version, course_id
            )
        return updated

    def list_categories(
        self, actor: UserAccount, *, course_id: str, grade_id: str
    ) -> list[ActivityCategory]:
        self._require_structure_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        return self._repository.list_categories(course_id, grade_id)

    def create_category(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        command: CategoryCommand,
    ) -> ActivityCategory:
        persisted = self._require_parameterizer(actor, course_id)
        self._require_grade(course_id, grade_id)
        normalized = self._validate_category(command)
        return self._repository.create_category(
            course_id=course_id,
            grade_id=grade_id,
            actor_user_id=persisted.user_id,
            command=normalized,
            audit_event=self._audit(
                persisted, "ACADEMIC_CATEGORY_CREATED", "category", None, "CREATED", course_id
            ),
        )

    def update_category(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        expected_version: int,
        command: CategoryCommand | None = None,
        inactivate: bool = False,
    ) -> ActivityCategory:
        persisted = (
            self._require_structure_manager(actor, course_id)
            if inactivate
            else self._require_parameterizer(actor, course_id)
        )
        self._require_version(expected_version)
        self._require_category(course_id, grade_id, category_id)
        normalized = self._validate_category(command) if command is not None else None
        updated = self._repository.update_category(
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=normalized,
            inactivate=inactivate,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_CATEGORY_INACTIVATED" if inactivate else "ACADEMIC_CATEGORY_UPDATED",
                "category",
                category_id,
                "INACTIVATED" if inactivate else "UPDATED",
                course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(
                persisted, "CATEGORY", category_id, expected_version, course_id
            )
        return updated

    def create_subcategory(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        command: SubcategoryCommand,
    ) -> ActivitySubcategory:
        persisted = self._require_parameterizer(actor, course_id)
        self._require_category(course_id, grade_id, category_id)
        normalized = self._validate_subcategory(command)
        return self._repository.create_subcategory(
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            actor_user_id=persisted.user_id,
            command=normalized,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_SUBCATEGORY_CREATED",
                "subcategory",
                None,
                "CREATED",
                course_id,
            ),
        )

    def update_subcategory(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        subcategory_id: str,
        expected_version: int,
        command: SubcategoryCommand | None = None,
        inactivate: bool = False,
    ) -> ActivitySubcategory:
        persisted = (
            self._require_structure_manager(actor, course_id)
            if inactivate
            else self._require_parameterizer(actor, course_id)
        )
        self._require_version(expected_version)
        if self._repository.get_subcategory(
            course_id, grade_id, category_id, subcategory_id
        ) is None:
            raise AcademicCatalogNotFoundError(
                "Subcategoria AC não encontrada nesta grade."
            )
        normalized = self._validate_subcategory(command) if command is not None else None
        updated = self._repository.update_subcategory(
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            subcategory_id=subcategory_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=normalized,
            inactivate=inactivate,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_SUBCATEGORY_INACTIVATED" if inactivate else "ACADEMIC_SUBCATEGORY_UPDATED",
                "subcategory",
                subcategory_id,
                "INACTIVATED" if inactivate else "UPDATED",
                course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(
                persisted,
                "SUBCATEGORY",
                subcategory_id,
                expected_version,
                course_id,
            )
        return updated

    def activate_subcategory(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        subcategory_id: str,
        expected_version: int,
    ) -> ActivitySubcategory:
        persisted = self._require_structural_activator(actor, course_id)
        self._require_version(expected_version)
        subcategory = self._repository.get_subcategory(course_id, grade_id, category_id, subcategory_id)
        if subcategory is None:
            raise AcademicCatalogNotFoundError("Subcategoria AC não encontrada nesta grade.")
        self._require_draft_for_activation(subcategory, "subcategoria")
        updated = self._repository.update_subcategory(
            course_id=course_id,
            grade_id=grade_id,
            category_id=category_id,
            subcategory_id=subcategory_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=None,
            inactivate=False,
            activate=True,
            audit_event=self._audit(
                persisted, "ACADEMIC_SUBCATEGORY_ACTIVATED", "subcategory", subcategory_id,
                "ACTIVATED", course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(persisted, "SUBCATEGORY", subcategory_id, expected_version, course_id)
        return updated

    def list_rules(
        self, actor: UserAccount, *, course_id: str, grade_id: str
    ) -> list[CurricularRule]:
        self._require_structure_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        return self._repository.list_rules(course_id, grade_id)

    def create_rule(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        command: RuleCommand,
    ) -> CurricularRule:
        persisted = self._require_parameterizer(actor, course_id)
        self._require_grade(course_id, grade_id)
        normalized = self._validate_rule(command)
        self._validate_rule_references(course_id, grade_id, normalized)
        return self._repository.create_rule(
            course_id=course_id,
            grade_id=grade_id,
            actor_user_id=persisted.user_id,
            command=normalized,
            audit_event=self._audit(
                persisted, "ACADEMIC_RULE_CREATED", "rule", None, "CREATED", course_id
            ),
        )

    def list_requirements(
        self, actor: UserAccount, *, course_id: str, grade_id: str
    ) -> list[CurricularRequirement]:
        self._require_structure_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        return [
            requirement
            for requirement in self._repository.list_requirements(grade_id)
            if requirement.nature is CurricularRequirementNature.AC
        ]

    def create_requirement(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        command: RequirementCommand,
    ) -> CurricularRequirement:
        persisted = self._require_parameterizer(actor, course_id)
        self._require_grade(course_id, grade_id)
        normalized = self._validate_requirement(command)
        return self._repository.create_requirement(
            grade_id=grade_id,
            actor_user_id=persisted.user_id,
            command=normalized,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_REQUIREMENT_CREATED",
                "requirement",
                None,
                "CREATED",
                course_id,
            ),
        )

    def activate_requirement(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        requirement_id: str,
    ) -> CurricularRequirement:
        persisted = self._require_structural_activator(actor, course_id)
        self._require_grade(course_id, grade_id)
        requirement = self._repository.get_requirement(grade_id, requirement_id)
        if requirement is None or requirement.nature is not CurricularRequirementNature.AC:
            raise AcademicCatalogNotFoundError(
                "Requisito curricular AC não encontrado nesta grade."
            )
        if requirement.required_hours < 1:
            raise InvalidAcademicCatalogError(
                "O requisito curricular AC precisa exigir ao menos uma hora antes da ativação."
            )
        if requirement.active:
            raise AcademicCatalogConflictError(
                "O requisito curricular AC já está ativo."
            )
        activated = self._repository.set_requirement_active(
            grade_id=grade_id,
            requirement_id=requirement_id,
            actor_user_id=persisted.user_id,
            active=True,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_REQUIREMENT_ACTIVATED",
                "requirement",
                requirement_id,
                "ACTIVATED",
                course_id,
            ),
        )
        if activated is None:
            raise AcademicCatalogConflictError(
                "O requisito curricular mudou antes da ativação; recarregue o registro."
            )
        return activated

    def inactivate_requirement(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        requirement_id: str,
    ) -> CurricularRequirement:
        persisted = self._require_structure_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        requirement = self._repository.get_requirement(grade_id, requirement_id)
        if requirement is None or requirement.nature is not CurricularRequirementNature.AC:
            raise AcademicCatalogNotFoundError(
                "Requisito curricular AC não encontrado nesta grade."
            )
        if not requirement.active:
            raise AcademicCatalogConflictError(
                "O requisito curricular AC já está inativo."
            )
        inactive = self._repository.set_requirement_active(
            grade_id=grade_id,
            requirement_id=requirement_id,
            actor_user_id=persisted.user_id,
            active=False,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_REQUIREMENT_INACTIVATED",
                "requirement",
                requirement_id,
                "INACTIVATED",
                course_id,
            ),
        )
        if inactive is None:
            raise AcademicCatalogConflictError(
                "O requisito curricular mudou antes da inativação; recarregue o registro."
            )
        return inactive

    def update_rule(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        rule_id: str,
        expected_version: int,
        command: RuleCommand | None = None,
        inactivate: bool = False,
    ) -> CurricularRule:
        persisted = (
            self._require_structure_manager(actor, course_id)
            if inactivate
            else self._require_parameterizer(actor, course_id)
        )
        self._require_version(expected_version)
        if self._repository.get_rule(course_id, grade_id, rule_id) is None:
            raise AcademicCatalogNotFoundError("Regra não encontrada nesta grade.")
        normalized = self._validate_rule(command) if command is not None else None
        if normalized is not None:
            self._validate_rule_references(course_id, grade_id, normalized)
        updated = self._repository.update_rule(
            course_id=course_id,
            grade_id=grade_id,
            rule_id=rule_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=normalized,
            inactivate=inactivate,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_RULE_INACTIVATED" if inactivate else "ACADEMIC_RULE_UPDATED",
                "rule",
                rule_id,
                "INACTIVATED" if inactivate else "UPDATED",
                course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(
                persisted, "RULE", rule_id, expected_version, course_id
            )
        return updated

    def activate_rule(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        rule_id: str,
        expected_version: int,
    ) -> CurricularRule:
        persisted = self._require_structural_activator(actor, course_id)
        self._require_version(expected_version)
        rule = self._repository.get_rule(course_id, grade_id, rule_id)
        if rule is None:
            raise AcademicCatalogNotFoundError("Regra não encontrada nesta grade.")
        self._require_draft_for_activation(rule, "regra")
        updated = self._repository.update_rule(
            course_id=course_id,
            grade_id=grade_id,
            rule_id=rule_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=None,
            inactivate=False,
            activate=True,
            audit_event=self._audit(
                persisted, "ACADEMIC_RULE_ACTIVATED", "rule", rule_id,
                "ACTIVATED", course_id,
            ),
        )
        if updated is None:
            self._raise_missing_or_conflict(persisted, "RULE", rule_id, expected_version, course_id)
        return updated

    def list_history(
        self,
        actor: UserAccount,
        *,
        entity_type: str,
        entity_id: str,
        course_id: str | None = None,
    ) -> list[AcademicCatalogHistoryEntry]:
        normalized_type = entity_type.strip().upper()
        if normalized_type == "COURSE":
            self._require_course_manager(actor)
        elif normalized_type == "GRADE" and course_id:
            self._require_structure_manager(actor, course_id)
        elif normalized_type in {"CATEGORY", "SUBCATEGORY", "RULE"} and course_id:
            self._require_structure_manager(actor, course_id)
        else:
            raise InvalidAcademicCatalogError("Tipo de histórico ou curso inválido.")
        return self._repository.list_history(
            entity_type=normalized_type,
            entity_id=entity_id,
            course_id=course_id,
        )

    def _require_course_manager(self, actor: UserAccount) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is not UserProfile.ADMINISTRADOR:
            self._record_denial(
                persisted,
                Capability.MANAGE_COURSES_AND_GRADES,
                "PROFILE_NOT_ELIGIBLE",
            )
            raise AcademicCatalogPermissionError(
                "A administração de cursos e grades exige administrador global."
            )
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        return persisted

    def _require_structure_manager(
        self, actor: UserAccount, course_id: str
    ) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        self._require_course(course_id)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is UserProfile.VALIDADOR:
            self._require_validator_succession_scope(persisted, course_id)
            return persisted
        raise AcademicCatalogPermissionError(
            "Perfil sem autorização para gerir a estrutura acadêmica."
        )

    def _require_structural_activator(
        self, actor: UserAccount, course_id: str
    ) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is not UserProfile.VALIDADOR:
            raise AcademicCatalogPermissionError(
                "Ativação de estrutura acadêmica é exclusiva do Professor Validador."
            )
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES)
        self._require_validator_succession_scope(persisted, course_id)
        return persisted

    def _require_parameterizer(
        self, actor: UserAccount, course_id: str
    ) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PARAMETERIZE_COURSE_RULES)
        course = self._require_course(course_id)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            self._record_denial(
                persisted,
                Capability.PARAMETERIZE_COURSE_RULES,
                "PROFILE_NOT_ELIGIBLE",
                course_id,
            )
            raise AcademicCatalogPermissionError(
                "Perfil sem autorização para parametrizar regras curriculares."
            )
        try:
            assignment = self._repository.get_validator_course_assignment(
                user_id=persisted.user_id, course_id=course_id
            )
        except Exception as exc:
            raise AcademicCatalogPermissionError(
                "Não foi possível confirmar o escopo do curso."
            ) from exc
        if not course.active or not self._assignment_is_current(assignment, datetime.now(UTC)):
            self._record_denial(
                persisted,
                Capability.PARAMETERIZE_COURSE_RULES,
                "COURSE_SCOPE_NOT_ACTIVE",
                course_id,
            )
            raise AcademicCatalogPermissionError(
                "Usuário sem delegação ativa para parametrizar este curso."
            )
        if not assignment.can_parameterize_rules:
            self._record_denial(
                persisted,
                Capability.PARAMETERIZE_COURSE_RULES,
                "PARAMETERIZATION_FLAG_NOT_ACTIVE",
                course_id,
            )
            raise AcademicCatalogPermissionError(
                "Usuário sem can_parameterize_rules para parametrizar este curso."
            )
        return persisted

    @staticmethod
    def _assignment_is_current(
        assignment: ValidatorCourseAssignment | None, now: datetime
    ) -> bool:
        return bool(
            assignment is not None
            and assignment.active
            and (assignment.valid_from is None or assignment.valid_from <= now)
            and (assignment.valid_to is None or assignment.valid_to > now)
        )

    def _validator_has_current_assignment(
        self, actor: UserAccount, course_id: str
    ) -> bool:
        return self._assignment_is_current(
            self._repository.get_validator_course_assignment(
                user_id=actor.user_id, course_id=course_id
            ),
            datetime.now(UTC),
        )

    def _persisted_actor(self, actor: UserAccount) -> UserAccount:
        try:
            persisted = self._account_repository.get(actor.user_id)
        except Exception as exc:
            raise AcademicCatalogPermissionError(
                "Não foi possível confirmar a conta atual."
            ) from exc
        if (
            persisted is None
            or persisted.user_id != actor.user_id
            or persisted.profile != actor.profile
            or not persisted.active
        ):
            self._record_denial(
                actor,
                Capability.PARAMETERIZE_COURSE_RULES,
                "ACCOUNT_INACTIVE_OR_INCONSISTENT",
            )
            raise AcademicCatalogPermissionError("Conta atual inativa ou inconsistente.")
        return persisted

    def _require_capability(self, actor: UserAccount, capability: Capability) -> None:
        try:
            grants = self._privilege_repository.list_active_capabilities(actor.user_id)
        except Exception as exc:
            raise AcademicCatalogPermissionError(
                "Não foi possível confirmar a capacidade atual."
            ) from exc
        decision = decide_authorization(
            AuthorizationRequest(
                actor=actor,
                required_capability=capability,
                granted_capabilities=grants,
            )
        )
        if decision is not AuthorizationDecision.ALLOW:
            self._record_denial(actor, capability, "CAPABILITY_NOT_ACTIVE")
            raise AcademicCatalogPermissionError(
                f"Conta sem a capacidade persistida {capability.value}."
            )

    def _require_course(self, course_id: str) -> Course:
        course = self._repository.get_course(course_id)
        if course is None or course.course_id != course_id:
            raise AcademicCatalogNotFoundError("Curso não encontrado.")
        return course

    def _require_grade(self, course_id: str, grade_id: str) -> CurriculumGrade:
        grade = self._repository.get_grade(course_id, grade_id)
        if grade is None or grade.course_id != course_id:
            raise AcademicCatalogNotFoundError("Grade não encontrada neste curso.")
        return grade

    def _require_category(
        self, course_id: str, grade_id: str, category_id: str
    ) -> ActivityCategory:
        category = self._repository.get_category(course_id, grade_id, category_id)
        if category is None or category.nature is not CurricularRequirementNature.AC:
            raise AcademicCatalogNotFoundError("Categoria AC não encontrada nesta grade.")
        return category

    @staticmethod
    def _require_draft_for_activation(entity: object, label: str) -> None:
        if getattr(entity, "administrative_status", None) is not AcademicCatalogState.DRAFT:
            raise AcademicCatalogConflictError(
                f"Somente {label} em DRAFT pode ser ativada explicitamente."
            )

    def _validate_rule_references(
        self, course_id: str, grade_id: str, command: RuleCommand
    ) -> None:
        self._require_category(course_id, grade_id, command.category_id)
        if command.subcategory_id is not None:
            subcategory = self._repository.get_subcategory(
                course_id,
                grade_id,
                command.category_id,
                command.subcategory_id,
            )
            if subcategory is None:
                raise InvalidAcademicCatalogError(
                    "A subcategoria não pertence à categoria, grade e curso informados."
                )

    @staticmethod
    def _validate_course(command: CourseCommand) -> CourseCommand:
        name = _required_text(command.name, "nome do curso", 160)
        code = _required_text(command.code, "código do curso", 40).upper()
        return CourseCommand(name=name, code=code)

    @staticmethod
    def _validate_grade(command: GradeCommand) -> GradeCommand:
        name = _required_text(command.name, "nome da grade", 160)
        _validate_year_range(command.admission_year_start, command.admission_year_end)
        return GradeCommand(name, command.admission_year_start, command.admission_year_end)

    @staticmethod
    def _validate_category(command: CategoryCommand) -> CategoryCommand:
        if command.nature is not CurricularRequirementNature.AC:
            raise InvalidAcademicCatalogError(
                "Novas categorias devem usar exclusivamente a natureza AC."
            )
        return CategoryCommand(
            name=_required_text(command.name, "nome da categoria", 160),
            description=_optional_text(command.description, 500),
            requires_manual_review=bool(command.requires_manual_review),
            nature=CurricularRequirementNature.AC,
        )

    @staticmethod
    def _validate_subcategory(command: SubcategoryCommand) -> SubcategoryCommand:
        return SubcategoryCommand(
            name=_required_text(command.name, "nome da subcategoria", 160),
            description=_optional_text(command.description, 500),
        )

    @staticmethod
    def _validate_rule(command: RuleCommand) -> RuleCommand:
        category_id = _required_text(command.category_id, "categoria", 80)
        subcategory_id = _optional_text(command.subcategory_id, 80)
        if command.limit_value < 0:
            raise InvalidAcademicCatalogError("O valor limite não pode ser negativo.")
        _validate_year_range(command.admission_year_start, command.admission_year_end)
        if (
            command.effective_from is not None
            and command.effective_to is not None
            and command.effective_from > command.effective_to
        ):
            raise InvalidAcademicCatalogError("A vigência inicial deve preceder a final.")
        manual = command.limit_type is CurricularRuleLimitType.MANUAL_REVIEW
        if manual and (command.limit_value != 0 or not command.requires_manual_review):
            raise InvalidAcademicCatalogError(
                "Análise manual exige valor zero e sinalização explícita."
            )
        if not manual and command.requires_manual_review:
            raise InvalidAcademicCatalogError(
                "A sinalização manual só pode acompanhar o tipo MANUAL_REVIEW."
            )
        return RuleCommand(
            category_id=category_id,
            subcategory_id=subcategory_id,
            limit_type=command.limit_type,
            limit_value=command.limit_value,
            limit_unit=command.limit_unit,
            admission_year_start=command.admission_year_start,
            admission_year_end=command.admission_year_end,
            effective_from=_utc(command.effective_from),
            effective_to=_utc(command.effective_to),
            requires_formal_proof=bool(command.requires_formal_proof),
            requires_manual_review=manual,
            allows_unlisted=False if not manual else bool(command.allows_unlisted),
        )

    @staticmethod
    def _validate_requirement(command: RequirementCommand) -> RequirementCommand:
        if command.nature is not CurricularRequirementNature.AC:
            raise InvalidAcademicCatalogError(
                "A administração exige um requisito curricular de natureza AC."
            )
        if not isinstance(command.required_hours, int) or command.required_hours < 1:
            raise InvalidAcademicCatalogError(
                "O requisito curricular AC deve exigir ao menos uma hora."
            )
        return RequirementCommand(
            required_hours=command.required_hours,
            mandatory=bool(command.mandatory),
            nature=CurricularRequirementNature.AC,
        )

    @staticmethod
    def _require_version(version: int) -> None:
        if not isinstance(version, int) or version < 1:
            raise AcademicCatalogConflictError("Versão administrativa inválida.")

    def _raise_missing_or_conflict(
        self,
        actor: UserAccount,
        entity_type: str,
        entity_id: str,
        expected_version: int,
        course_id: str | None = None,
    ) -> None:
        self._audit_service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type="ACADEMIC_CATALOG_CHANGE_CONFLICT",
                detail=(
                    f"entity={entity_type.lower()};result=CONFLICT;"
                    "reason=STALE_VERSION"
                ),
                entity_type=entity_type.lower(),
                entity_id=entity_id,
                course_id=course_id,
                result="CONFLICT",
            )
        )
        raise AcademicCatalogConflictError(
            f"Versão {expected_version} obsoleta; recarregue o registro antes de alterar."
        )

    def _record_denial(
        self,
        actor: UserAccount,
        capability: Capability,
        reason: str,
        course_id: str | None = None,
    ) -> None:
        self._audit_service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type="ACADEMIC_CATALOG_ACCESS_DENIED",
                detail=(
                    "entity=academic_catalog;result=DENIED;"
                    f"reason={reason};required_capability={capability.value}"
                ),
                entity_type="academic_catalog",
                entity_id=course_id or actor.user_id,
                course_id=course_id,
                result="DENIED",
            )
        )

    def _audit(
        self,
        actor: UserAccount,
        action_type: str,
        entity_type: str,
        entity_id: str | None,
        result: str,
        course_id: str | None = None,
    ) -> AuditEvent:
        return self._audit_service.prepare_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type=action_type,
                detail=(
                    f"entity={entity_type};result={result};"
                    f"required_capability={self._capability_for(entity_type).value}"
                ),
                entity_type=entity_type,
                entity_id=entity_id,
                course_id=course_id,
                result=result,
            )
        )

    @staticmethod
    def _capability_for(entity_type: str) -> Capability:
        if entity_type in {"course", "grade", "grade_succession"}:
            return Capability.MANAGE_COURSES_AND_GRADES
        return Capability.PARAMETERIZE_COURSE_RULES


def _required_text(value: str, field_name: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise InvalidAcademicCatalogError(f"Informe {field_name}.")
    normalized = " ".join(value.strip().split())
    if not normalized or len(normalized) > maximum:
        raise InvalidAcademicCatalogError(
            f"Informe {field_name} com até {maximum} caracteres."
        )
    return normalized


def _optional_text(value: str | None, maximum: int) -> str | None:
    if value is None:
        return None
    normalized = " ".join(value.strip().split())
    if not normalized:
        return None
    if len(normalized) > maximum:
        raise InvalidAcademicCatalogError(
            f"O texto deve ter no máximo {maximum} caracteres."
        )
    return normalized


def _validate_year_range(start: int | None, end: int | None) -> None:
    for value in (start, end):
        if value is not None and (value < 1950 or value > 2200):
            raise InvalidAcademicCatalogError("Informe uma vigência acadêmica válida.")
    if start is not None and end is not None and start > end:
        raise InvalidAcademicCatalogError("O início da vigência deve preceder o fim.")


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidAcademicCatalogError("A vigência deve informar fuso horário.")
    return value.astimezone(UTC)
