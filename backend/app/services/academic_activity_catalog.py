from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
from typing import Protocol
from uuid import uuid4

from backend.app.domain.academic import (
    AcademicActivity,
    AcademicActivityCatalog,
    AcademicActivityGlobalRule,
    AcademicActivityItem,
    AcademicActivityRule,
    AcademicActivityVersion,
    AcademicActivityVersionStatus,
    AcademicActivityTaxonomy,
    AcademicCatalogState,
    CurriculumGrade,
)
from backend.app.domain.academic_binding import AcademicBindingStatus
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


class AcademicActivityCatalogError(ValueError):
    """Base error for the V22 academic activity catalog contract."""


class AcademicActivityCatalogPermissionError(AcademicActivityCatalogError):
    pass


class AcademicActivityCatalogNotFoundError(AcademicActivityCatalogError):
    pass


class AcademicActivityCatalogPreconditionError(AcademicActivityCatalogError):
    code = "VERSION_CONFLICT"


class AcademicActivityCatalogUniquenessError(AcademicActivityCatalogError):
    code = "UNIQUE_CONFLICT"


class AcademicActivityCatalogDomainConflictError(AcademicActivityCatalogError):
    code = "DOMAIN_CONFLICT"


class InvalidAcademicActivityCatalogError(AcademicActivityCatalogError):
    pass


@dataclass(frozen=True, slots=True)
class AcademicRuleParameterDefinition:
    key: str
    label: str
    description: str
    parameter_type: str
    required: bool
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True, slots=True)
class AcademicRuleDefinition:
    code: str
    name: str
    description: str
    parameters: tuple[AcademicRuleParameterDefinition, ...]
    allows_multiple: bool


# Existing V22 API evidence exercises these four codes. This registry is the
# backend source of truth consumed by the pedagogical form.
ACADEMIC_RULE_DEFINITIONS: tuple[AcademicRuleDefinition, ...] = (
    AcademicRuleDefinition(
        "MIN_HOURS", "Carga horária mínima", "Exige uma carga horária mínima.",
        (AcademicRuleParameterDefinition("value", "Horas mínimas", "Quantidade mínima de horas.", "number", True, 0),), True,
    ),
    AcademicRuleDefinition(
        "MAX_HOURS", "Carga horária máxima", "Limita a carga horária reconhecida.",
        (AcademicRuleParameterDefinition("value", "Horas máximas", "Quantidade máxima de horas.", "number", True, 0),), True,
    ),
    AcademicRuleDefinition(
        "REQUIRES_PROOF", "Exige comprovante", "Indica se há comprovante obrigatório.",
        (AcademicRuleParameterDefinition("value", "Exige comprovante", "Escolha se o comprovante é obrigatório.", "boolean", True),), True,
    ),
    AcademicRuleDefinition(
        "TOTAL_HOURS", "Carga horária total", "Define a carga horária total da versão.",
        (AcademicRuleParameterDefinition("value", "Horas totais", "Quantidade total de horas.", "number", True, 0),), True,
    ),
)


@dataclass(frozen=True, slots=True)
class AcademicActivityCommand:
    name: str
    description: str | None = None
    required_hours: int = 0


@dataclass(frozen=True, slots=True)
class AcademicActivityItemCommand:
    name: str
    description: str | None = None
    taxonomy_id: str | None = None
    rules: tuple["AcademicActivityRuleCommand", ...] = ()


@dataclass(frozen=True, slots=True)
class AcademicActivityRuleCommand:
    rule_kind: str
    rule_content: dict[str, object]


@dataclass(frozen=True, slots=True)
class AcademicActivityGlobalRuleCommand:
    rule_kind: str
    rule_content: dict[str, object]


@dataclass(frozen=True, slots=True)
class AcademicActivityVersionCommand:
    effective_from: datetime
    effective_to: datetime | None = None
    items: tuple[AcademicActivityItemCommand, ...] = ()
    global_rules: tuple[AcademicActivityGlobalRuleCommand, ...] = ()


class AcademicActivityCatalogRepository(Protocol):
    def get_course(self, course_id: str): ...

    def get_grade(self, course_id: str, grade_id: str) -> CurriculumGrade | None: ...

    def get_validator_course_assignment(self, *, user_id: str, course_id: str): ...

    def get_academic_activity_taxonomy(
        self, *, course_id: str, taxonomy_id: str
    ) -> AcademicActivityTaxonomy | None: ...

    def list_academic_activity_taxonomies(
        self, *, course_id: str
    ) -> list[AcademicActivityTaxonomy]: ...

    def list_academic_activities(
        self, *, course_id: str, grade_id: str
    ) -> list[AcademicActivity]: ...

    def get_academic_activity(
        self, *, course_id: str, grade_id: str, activity_id: str
    ) -> AcademicActivity | None: ...

    def create_academic_activity(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        command: AcademicActivityCommand,
        audit_event: AuditEvent,
    ) -> AcademicActivity: ...

    def update_academic_activity(
        self,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        actor_user_id: str,
        expected_version: int,
        command: AcademicActivityCommand | None,
        inactivate: bool,
        audit_event: AuditEvent,
    ) -> AcademicActivity | None: ...

    def approve_academic_grade(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> CurriculumGrade | None: ...

    def approve_academic_activity(
        self,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        actor_user_id: str,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> AcademicActivity | None: ...

    def list_academic_activity_versions(
        self, *, course_id: str, grade_id: str, activity_id: str
    ) -> list[AcademicActivityVersion]: ...

    def get_academic_activity_version(
        self, *, course_id: str, grade_id: str, activity_version_id: str
    ) -> AcademicActivityVersion | None: ...

    def create_academic_activity_version(
        self,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        actor_user_id: str,
        effective_from: datetime,
        effective_to: datetime | None,
        canonical_content: dict[str, object],
        items: tuple[AcademicActivityItemCommand, ...],
        global_rules: tuple[AcademicActivityGlobalRuleCommand, ...],
        audit_event: AuditEvent,
    ) -> AcademicActivityVersion: ...

    def replace_academic_activity_version_draft(
        self,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        activity_version_id: str,
        actor_user_id: str,
        expected_state_version: int,
        effective_from: datetime,
        effective_to: datetime | None,
        canonical_content: dict[str, object],
        items: tuple[AcademicActivityItemCommand, ...],
        global_rules: tuple[AcademicActivityGlobalRuleCommand, ...],
        audit_event: AuditEvent,
    ) -> AcademicActivityVersion | None: ...

    def transition_academic_activity_version(
        self,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        activity_version_id: str,
        expected_state_version: int,
        source_status: AcademicActivityVersionStatus,
        target_status: AcademicActivityVersionStatus,
        actor_user_id: str,
        audit_event: AuditEvent,
    ) -> AcademicActivityVersion | None: ...

    def get_academic_activity_catalog(
        self, *, course_id: str, grade_id: str, activity_id: str, version_id: str | None
    ) -> AcademicActivityCatalog | None: ...


class AcademicActivityBindingRepository(Protocol):
    def get_binding_for_student(self, student_user_id: str): ...


class AcademicActivityCatalogService:
    """Application boundary for the new V22 AC aggregate."""

    def __init__(
        self,
        *,
        repository: AcademicActivityCatalogRepository,
        binding_repository: AcademicActivityBindingRepository,
        account_repository: UserAccountRepository,
        privilege_repository: PrivilegeRepository,
        audit_service: AuditService,
    ) -> None:
        self._repository = repository
        self._binding_repository = binding_repository
        self._account_repository = account_repository
        self._privilege_repository = privilege_repository
        self._audit_service = audit_service

    def list_activities(self, actor: UserAccount, *, course_id: str, grade_id: str):
        student = actor.profile is UserProfile.ALUNO
        if student:
            self._require_student_catalog_access(actor, course_id=course_id, grade_id=grade_id)
        else:
            self._require_structural_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        activities = self._repository.list_academic_activities(course_id=course_id, grade_id=grade_id)
        if not student:
            return activities
        now = datetime.now(UTC)
        published = []
        for activity in activities:
            if activity.state is not AcademicCatalogState.ACTIVE:
                continue
            catalog = self._repository.get_academic_activity_catalog(
                course_id=course_id,
                grade_id=grade_id,
                activity_id=activity.activity_id,
                version_id=None,
            )
            if (
                catalog is not None
                and catalog.version is not None
                and catalog.version.status is AcademicActivityVersionStatus.ACTIVE
                and catalog.version.effective_from <= now
                and (catalog.version.effective_to is None or now < catalog.version.effective_to)
            ):
                published.append(activity)
        return published

    def list_rule_types(
        self, actor: UserAccount, *, course_id: str, grade_id: str
    ) -> tuple[AcademicRuleDefinition, ...]:
        self._require_structural_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        return ACADEMIC_RULE_DEFINITIONS

    def list_taxonomies(
        self, actor: UserAccount, *, course_id: str, grade_id: str
    ) -> list[AcademicActivityTaxonomy]:
        self._require_structural_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        return self._repository.list_academic_activity_taxonomies(course_id=course_id)

    def create_activity(
        self, actor: UserAccount, *, course_id: str, grade_id: str, command: AcademicActivityCommand
    ) -> AcademicActivity:
        persisted = self._require_structural_manager(actor, course_id)
        self._require_grade(course_id, grade_id)
        normalized = self._validate_activity(command)
        return self._repository.create_academic_activity(
            course_id=course_id,
            grade_id=grade_id,
            actor_user_id=persisted.user_id,
            command=normalized,
            audit_event=self._audit(persisted, "ACADEMIC_ACTIVITY_CREATED", "ACTIVITY", course_id),
        )

    def approve_grade(
        self, actor: UserAccount, *, course_id: str, grade_id: str, expected_version: int
    ) -> CurriculumGrade:
        persisted = self._require_activator(actor, course_id)
        if expected_version < 1:
            raise AcademicActivityCatalogPreconditionError("A versão da grade é inválida.")
        grade = self._require_grade(course_id, grade_id)
        if grade.administrative_status is not AcademicCatalogState.DRAFT:
            raise AcademicActivityCatalogDomainConflictError(
                "Somente uma Grade DRAFT pode ser aprovada pelo Professor Validador."
            )
        approved = self._repository.approve_academic_grade(
            course_id=course_id,
            grade_id=grade_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            audit_event=self._audit(persisted, "ACADEMIC_GRADE_APPROVED", "GRADE", course_id),
        )
        if approved is None:
            raise AcademicActivityCatalogPreconditionError("A versão da Grade está obsoleta.")
        return approved

    def update_activity(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        expected_version: int,
        command: AcademicActivityCommand | None = None,
        inactivate: bool = False,
    ) -> AcademicActivity:
        persisted = self._require_structural_manager(actor, course_id)
        if expected_version < 1:
            raise AcademicActivityCatalogPreconditionError("A versão da AC é inválida.")
        activity = self._require_activity(course_id, grade_id, activity_id)
        if command is None and not inactivate:
            raise InvalidAcademicActivityCatalogError("Informe uma alteração da AC.")
        if command is not None and activity.state is not AcademicCatalogState.DRAFT:
            raise AcademicActivityCatalogDomainConflictError(
                "Somente uma AC DRAFT pode ser editada."
            )
        normalized = self._validate_activity(command) if command is not None else None
        updated = self._repository.update_academic_activity(
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            command=normalized,
            inactivate=inactivate,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_ACTIVITY_INACTIVATED" if inactivate else "ACADEMIC_ACTIVITY_UPDATED",
                "ACTIVITY",
                course_id,
            ),
        )
        if updated is None:
            raise AcademicActivityCatalogPreconditionError(
                "A AC foi alterada por outra operação ou não pode ser inativada."
            )
        return updated

    def approve_activity(
        self, actor: UserAccount, *, course_id: str, grade_id: str, activity_id: str, expected_version: int
    ) -> AcademicActivity:
        persisted = self._require_activator(actor, course_id)
        activity = self._require_activity(course_id, grade_id, activity_id)
        if activity.state is not AcademicCatalogState.DRAFT:
            raise AcademicActivityCatalogDomainConflictError(
                "Somente uma AC DRAFT pode ser aprovada pelo Professor Validador."
            )
        approved = self._repository.approve_academic_activity(
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            actor_user_id=persisted.user_id,
            expected_version=expected_version,
            audit_event=self._audit(persisted, "ACADEMIC_ACTIVITY_APPROVED", "ACTIVITY", course_id),
        )
        if approved is None:
            raise AcademicActivityCatalogPreconditionError("A versão estrutural da AC está obsoleta.")
        return approved

    def list_versions(
        self, actor: UserAccount, *, course_id: str, grade_id: str, activity_id: str
    ) -> list[AcademicActivityVersion]:
        # Version history includes DRAFT content. It is therefore readable
        # only by a delegated validator with publication authority; students
        # use the filtered published-catalog endpoints instead.
        self._require_structural_manager(actor, course_id)
        self._require_activity(course_id, grade_id, activity_id)
        return self._repository.list_academic_activity_versions(
            course_id=course_id, grade_id=grade_id, activity_id=activity_id
        )

    def create_version(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        command: AcademicActivityVersionCommand,
    ) -> AcademicActivityVersion:
        persisted = self._require_parameterizer(actor, course_id)
        activity = self._require_activity(course_id, grade_id, activity_id)
        if activity.state is not AcademicCatalogState.ACTIVE:
            raise AcademicActivityCatalogDomainConflictError(
                "A AC precisa estar aprovada antes de receber conteúdo pedagógico."
            )
        normalized = self._validate_version(command, course_id=course_id)
        content = self._canonical_content(activity, normalized)
        return self._repository.create_academic_activity_version(
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            actor_user_id=persisted.user_id,
            effective_from=normalized.effective_from,
            effective_to=normalized.effective_to,
            canonical_content=content,
            items=normalized.items,
            global_rules=normalized.global_rules,
            audit_event=self._audit(persisted, "ACADEMIC_ACTIVITY_VERSION_CREATED", "ACTIVITY_VERSION", course_id),
        )

    def replace_draft_version(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        activity_version_id: str,
        expected_state_version: int,
        command: AcademicActivityVersionCommand,
    ) -> AcademicActivityVersion:
        persisted = self._require_parameterizer(actor, course_id)
        version = self._require_version(course_id, grade_id, activity_id, activity_version_id)
        if version.status is not AcademicActivityVersionStatus.DRAFT:
            raise AcademicActivityCatalogDomainConflictError("Somente versões DRAFT podem ser alteradas.")
        normalized = self._validate_version(command, course_id=course_id)
        updated = self._repository.replace_academic_activity_version_draft(
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            activity_version_id=activity_version_id,
            actor_user_id=persisted.user_id,
            expected_state_version=expected_state_version,
            effective_from=normalized.effective_from,
            effective_to=normalized.effective_to,
            canonical_content=self._canonical_content(
                self._require_activity(course_id, grade_id, activity_id), normalized
            ),
            items=normalized.items,
            global_rules=normalized.global_rules,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_ACTIVITY_VERSION_UPDATED",
                "ACTIVITY_VERSION",
                course_id,
                entity_id=activity_version_id,
            ),
        )
        if updated is None:
            raise AcademicActivityCatalogPreconditionError("A versão pedagógica está obsoleta.")
        return updated

    def publish_version(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        activity_version_id: str,
        expected_state_version: int,
    ) -> AcademicActivityVersion:
        persisted = self._require_activator(actor, course_id)
        version = self._require_version(course_id, grade_id, activity_id, activity_version_id)
        if version.status is not AcademicActivityVersionStatus.DRAFT:
            raise AcademicActivityCatalogDomainConflictError("Somente versões DRAFT podem ser publicadas.")
        if version.effective_from > datetime.now(UTC):
            raise AcademicActivityCatalogDomainConflictError("A vigência da versão ainda não começou.")
        published = self._repository.transition_academic_activity_version(
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            activity_version_id=activity_version_id,
            expected_state_version=expected_state_version,
            source_status=AcademicActivityVersionStatus.DRAFT,
            target_status=AcademicActivityVersionStatus.ACTIVE,
            actor_user_id=persisted.user_id,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_ACTIVITY_VERSION_PUBLISHED",
                "ACTIVITY_VERSION",
                course_id,
                entity_id=activity_version_id,
            ),
        )
        if published is None:
            raise AcademicActivityCatalogPreconditionError("A versão pedagógica está obsoleta ou não está em DRAFT.")
        return published

    def inactivate_version(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        activity_version_id: str,
        expected_state_version: int,
    ) -> AcademicActivityVersion:
        persisted = self._require_structural_manager(actor, course_id)
        version = self._require_version(course_id, grade_id, activity_id, activity_version_id)
        if version.status is not AcademicActivityVersionStatus.ACTIVE:
            raise AcademicActivityCatalogDomainConflictError("Somente versões ACTIVE podem ser inativadas.")
        inactive = self._repository.transition_academic_activity_version(
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            activity_version_id=activity_version_id,
            expected_state_version=expected_state_version,
            source_status=AcademicActivityVersionStatus.ACTIVE,
            target_status=AcademicActivityVersionStatus.INACTIVE,
            actor_user_id=persisted.user_id,
            audit_event=self._audit(
                persisted,
                "ACADEMIC_ACTIVITY_VERSION_INACTIVATED",
                "ACTIVITY_VERSION",
                course_id,
                entity_id=activity_version_id,
            ),
        )
        if inactive is None:
            raise AcademicActivityCatalogPreconditionError("A versão publicada está obsoleta.")
        return inactive

    def read_catalog(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        version_id: str | None = None,
    ) -> AcademicActivityCatalog:
        student = actor.profile is UserProfile.ALUNO
        if student:
            self._require_student_catalog_access(actor, course_id=course_id, grade_id=grade_id)
        else:
            self._require_structural_manager(actor, course_id)
        activity = self._require_activity(course_id, grade_id, activity_id)
        catalog = self._repository.get_academic_activity_catalog(
            course_id=course_id, grade_id=grade_id, activity_id=activity_id, version_id=version_id
        )
        if catalog is None:
            raise AcademicActivityCatalogNotFoundError("Catálogo pedagógico não encontrado.")
        if student:
            now = datetime.now(UTC)
            if (
                activity.state is not AcademicCatalogState.ACTIVE
                or catalog.version is None
                or catalog.version.status is not AcademicActivityVersionStatus.ACTIVE
                or catalog.version.effective_from > now
                or (catalog.version.effective_to is not None and now >= catalog.version.effective_to)
            ):
                raise AcademicActivityCatalogNotFoundError("Catálogo pedagógico publicado não encontrado.")
        return catalog

    def _require_student_catalog_access(
        self, actor: UserAccount, *, course_id: str, grade_id: str
    ) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is not UserProfile.ALUNO:
            self._deny("STUDENT_CATALOG_ACCESS_REQUIRED")
        self._require_capability(persisted, Capability.SUBMIT_OWN_CERTIFICATES)
        binding = self._binding_repository.get_binding_for_student(persisted.user_id)
        if (
            binding is None
            or binding.status is not AcademicBindingStatus.CONFIRMED
            or binding.course_id != course_id
            or binding.current_grade_id != grade_id
        ):
            self._deny("STUDENT_BINDING_CONTEXT_REQUIRED")
        return persisted

    def _require_admin(self, actor: UserAccount) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is not UserProfile.ADMINISTRADOR:
            self._deny("ADMINISTRATOR_STRUCTURAL_OPERATION_REQUIRED")
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        return persisted

    def _require_structural_manager(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.MANAGE_COURSES_AND_GRADES)
        self._require_course(course_id)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny("STRUCTURAL_MANAGER_PROFILE_REQUIRED")
        self._require_current_assignment(persisted, course_id, parameterize=False)
        return persisted

    def _require_activator(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny("VALIDATOR_ACTIVATION_REQUIRED")
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES)
        self._require_current_assignment(persisted, course_id, parameterize=False)
        return persisted

    def _require_publisher(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny("PUBLISHER_PROFILE_REQUIRED")
        self._require_current_assignment(persisted, course_id, parameterize=False)
        return persisted

    def _require_parameterizer(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PARAMETERIZE_COURSE_RULES)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny("PARAMETERIZER_PROFILE_REQUIRED")
        self._require_current_assignment(persisted, course_id, parameterize=True)
        return persisted

    def _require_current_assignment(self, actor: UserAccount, course_id: str, *, parameterize: bool) -> None:
        assignment = self._repository.get_validator_course_assignment(
            user_id=actor.user_id, course_id=course_id
        )
        now = datetime.now(UTC)
        if (
            assignment is None
            or not assignment.active
            or (assignment.valid_from is not None and assignment.valid_from > now)
            or (assignment.valid_to is not None and assignment.valid_to <= now)
            or (parameterize and not assignment.can_parameterize_rules)
        ):
            self._deny("COURSE_DELEGATION_NOT_CURRENT")

    def _persisted_actor(self, actor: UserAccount) -> UserAccount:
        persisted = self._account_repository.get(actor.user_id)
        if (
            persisted is None
            or persisted.user_id != actor.user_id
            or persisted.profile != actor.profile
            or not persisted.active
        ):
            self._deny("ACCOUNT_INACTIVE_OR_INCONSISTENT")
        return persisted

    def _require_capability(self, actor: UserAccount, capability: Capability) -> None:
        grants = self._privilege_repository.list_active_capabilities(actor.user_id)
        if decide_authorization(
            AuthorizationRequest(actor=actor, required_capability=capability, granted_capabilities=grants)
        ) is not AuthorizationDecision.ALLOW:
            self._deny("CAPABILITY_NOT_ACTIVE")

    def _deny(self, reason: str) -> None:
        raise AcademicActivityCatalogPermissionError(
            "Perfil, capacidade ou delegação por Curso insuficiente para esta operação."
        )

    def _require_grade(self, course_id: str, grade_id: str) -> CurriculumGrade:
        grade = self._repository.get_grade(course_id, grade_id)
        if grade is None:
            raise AcademicActivityCatalogNotFoundError("Grade não encontrada neste Curso.")
        return grade

    def _require_course(self, course_id: str):
        course = self._repository.get_course(course_id)
        if course is None:
            raise AcademicActivityCatalogNotFoundError("Curso não encontrado.")
        return course

    def _require_activity(self, course_id: str, grade_id: str, activity_id: str) -> AcademicActivity:
        activity = self._repository.get_academic_activity(
            course_id=course_id, grade_id=grade_id, activity_id=activity_id
        )
        if activity is None:
            raise AcademicActivityCatalogNotFoundError("AC não encontrada nesta Grade.")
        return activity

    def _require_version(self, course_id: str, grade_id: str, activity_id: str, version_id: str) -> AcademicActivityVersion:
        version = self._repository.get_academic_activity_version(
            course_id=course_id, grade_id=grade_id, activity_version_id=version_id
        )
        if version is None or version.activity_id != activity_id:
            raise AcademicActivityCatalogNotFoundError("Versão da AC não encontrada neste Curso.")
        return version

    @staticmethod
    def _validate_activity(command: AcademicActivityCommand) -> AcademicActivityCommand:
        name = command.name.strip()
        if not name or len(name) > 160:
            raise InvalidAcademicActivityCatalogError("O nome da AC deve ter entre 1 e 160 caracteres.")
        if command.required_hours < 0:
            raise InvalidAcademicActivityCatalogError("A carga horária da AC não pode ser negativa.")
        return AcademicActivityCommand(name, command.description.strip() if command.description else None, command.required_hours)

    def _validate_version(
        self, command: AcademicActivityVersionCommand, *, course_id: str
    ) -> AcademicActivityVersionCommand:
        if command.effective_from.tzinfo is None or command.effective_from.utcoffset() is None:
            raise InvalidAcademicActivityCatalogError("A vigência inicial precisa informar fuso horário.")
        effective_from = command.effective_from.astimezone(UTC)
        effective_to = command.effective_to.astimezone(UTC) if command.effective_to else None
        if effective_to is not None and effective_from >= effective_to:
            raise InvalidAcademicActivityCatalogError("A vigência final deve ser posterior à inicial.")
        items: list[AcademicActivityItemCommand] = []
        for item in command.items:
            name = item.name.strip()
            if not name or len(name) > 160:
                raise InvalidAcademicActivityCatalogError("O nome da Atividade deve ter entre 1 e 160 caracteres.")
            rules = tuple(self._validate_rule(rule) for rule in item.rules)
            taxonomy_id = item.taxonomy_id.strip() if item.taxonomy_id else None
            if taxonomy_id:
                taxonomy = self._repository.get_academic_activity_taxonomy(
                    course_id=course_id, taxonomy_id=taxonomy_id
                )
                if taxonomy is None or not taxonomy.active:
                    raise InvalidAcademicActivityCatalogError(
                        "A Categoria/Subcategoria selecionada não pertence ao catálogo institucional ativo."
                    )
            items.append(
                AcademicActivityItemCommand(
                    name, item.description.strip() if item.description else None, taxonomy_id, rules
                )
            )
        global_rules = tuple(
            AcademicActivityGlobalRuleCommand(normalized.rule_kind, normalized.rule_content)
            for normalized in (self._validate_rule(rule) for rule in command.global_rules)
        )
        return AcademicActivityVersionCommand(effective_from, effective_to, tuple(items), global_rules)

    @staticmethod
    def _validate_rule(
        rule: AcademicActivityRuleCommand | AcademicActivityGlobalRuleCommand,
    ) -> AcademicActivityRuleCommand:
        rule_kind = rule.rule_kind.strip().upper()
        definition = next(
            (item for item in ACADEMIC_RULE_DEFINITIONS if item.code == rule_kind),
            None,
        )
        if definition is None:
            raise InvalidAcademicActivityCatalogError(
                f"O tipo de Regra '{rule_kind or 'não informado'}' não é suportado pelo catálogo pedagógico."
            )
        if not isinstance(rule.rule_content, dict):
            raise InvalidAcademicActivityCatalogError("O conteúdo da Regra precisa ser estruturado.")
        expected_keys = {parameter.key for parameter in definition.parameters}
        if set(rule.rule_content) != expected_keys:
            raise InvalidAcademicActivityCatalogError(
                f"A Regra {definition.name} deve informar somente os parâmetros: {', '.join(sorted(expected_keys))}."
            )
        value = rule.rule_content.get("value")
        parameter = definition.parameters[0]
        if parameter.parameter_type == "boolean":
            valid = isinstance(value, bool)
        else:
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
            if valid and parameter.minimum is not None and value < parameter.minimum:
                valid = False
        if not valid:
            raise InvalidAcademicActivityCatalogError(
                f"O parâmetro {parameter.label} da Regra {definition.name} é inválido."
            )
        return AcademicActivityRuleCommand(rule_kind, dict(rule.rule_content))

    @staticmethod
    def _canonical_content(
        activity: AcademicActivity, command: AcademicActivityVersionCommand
    ) -> dict[str, object]:
        return {
            "schema_version": 1,
            "activity": {
                "activity_id": activity.activity_id,
                "name": activity.name,
                "required_hours": activity.required_hours,
            },
            "validity": {
                "effective_from": command.effective_from.isoformat(),
                "effective_to": command.effective_to.isoformat() if command.effective_to else None,
            },
            "items": [
                {
                    "name": item.name.strip(),
                    "description": item.description.strip() if item.description else None,
                    "taxonomy_id": item.taxonomy_id,
                    "rules": [
                        {"rule_kind": rule.rule_kind, "rule_content": rule.rule_content}
                        for rule in item.rules
                    ],
                }
                for item in command.items
            ],
            "global_rules": [
                {"rule_kind": rule.rule_kind, "rule_content": rule.rule_content}
                for rule in command.global_rules
            ],
        }

    def _audit(
        self,
        actor: UserAccount,
        action: str,
        entity_type: str,
        course_id: str,
        *,
        entity_id: str | None = None,
    ) -> AuditEvent:
        return self._audit_service.prepare_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type=action,
                detail=f"entity={entity_type.lower()};course_id={course_id};result=SUCCESS",
                entity_type=entity_type,
                entity_id=entity_id,
                course_id=course_id,
                result="SUCCESS",
            )
        )


def academic_activity_checksum(content: dict[str, object]) -> str:
    payload = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
