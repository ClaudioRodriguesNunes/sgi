from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
from typing import Protocol

from backend.app.domain.academic import (
    AcademicCatalogState,
    AcademicRuleVersion,
    ActivityCategory,
    Course,
    CurricularRequirement,
    CurricularRequirementNature,
    CurricularRule,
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
from backend.app.infrastructure.repositories import UserAccountRepository
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.privilege_administration import PrivilegeRepository


class AcademicRuleVersionError(ValueError):
    """Base error for immutable academic-rule version operations."""


class AcademicRuleVersionPermissionError(AcademicRuleVersionError):
    """Raised when profile, capability, or course scope is insufficient."""


class AcademicRuleVersionNotFoundError(AcademicRuleVersionError):
    """Raised when a scoped resource does not exist."""


class AcademicRuleVersionConflictError(AcademicRuleVersionError):
    """Raised for duplicate publication or stale administrative transition."""


class InvalidAcademicRuleVersionError(AcademicRuleVersionError):
    """Raised when a draft configuration cannot be safely published."""


@dataclass(frozen=True, slots=True)
class PublishAcademicRuleVersionCommand:
    effective_from: datetime
    effective_to: datetime | None = None


@dataclass(frozen=True, slots=True)
class ConfigureSubmissionDeadlineCommand:
    months: int = 6
    effective_from: datetime | None = None


class AcademicRuleVersionRepository(Protocol):
    def list_courses(self) -> list[Course]: ...

    def get_course(self, course_id: str) -> Course | None: ...

    def list_grades(self, course_id: str) -> list[CurriculumGrade]: ...

    def get_grade(self, course_id: str, grade_id: str) -> CurriculumGrade | None: ...

    def list_categories(self, course_id: str, grade_id: str) -> list[ActivityCategory]: ...

    def list_rules(self, course_id: str, grade_id: str) -> list[CurricularRule]: ...

    def list_requirements(self, grade_id: str) -> list[CurricularRequirement]: ...

    def get_validator_course_assignment(
        self, *, user_id: str, course_id: str
    ) -> ValidatorCourseAssignment | None: ...

    def create_rule_version(
        self,
        *,
        course_id: str,
        grade_id: str,
        checksum: str,
        canonical_content: dict[str, object],
        effective_from: datetime,
        effective_to: datetime | None,
        approved_by: str,
        approved_at: datetime,
        audit_event: AuditEvent,
    ) -> AcademicRuleVersion: ...

    def list_rule_versions(
        self, *, course_id: str, grade_id: str
    ) -> list[AcademicRuleVersion]: ...

    def activate_rule_version(
        self,
        *,
        course_id: str,
        grade_id: str,
        rule_version_id: str,
        expected_state_version: int,
        activated_by: str,
        activated_at: datetime,
        audit_event: AuditEvent,
    ) -> AcademicRuleVersion | None: ...

    def configure_submission_deadline(
        self, *, course_id: str, months: int, effective_from: datetime,
        configured_by: str, configured_at: datetime, audit_event: AuditEvent,
    ) -> SubmissionDeadlinePolicy: ...

    def transition_rule_version(
        self, *, course_id: str, grade_id: str, rule_version_id: str,
        expected_state_version: int, source_status: str, target_status: str,
        actor_user_id: str, note: str | None, audit_event: AuditEvent,
    ) -> AcademicRuleVersion | None: ...

    def deep_copy_rule_version(
        self, *, source_rule_version_id: str, destination_course_name: str,
        destination_course_code: str, actor_user_id: str,
        audit_event: AuditEvent,
    ) -> AcademicRuleVersion: ...


def canonical_rule_version_bytes(content: dict[str, object]) -> bytes:
    """Serialize only normative version content in a stable UTF-8 representation."""
    return json.dumps(
        content,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def academic_rule_version_checksum(content: dict[str, object]) -> str:
    return sha256(canonical_rule_version_bytes(content)).hexdigest()


class AcademicRuleVersionService:
    def __init__(
        self,
        *,
        repository: AcademicRuleVersionRepository,
        account_repository: UserAccountRepository,
        privilege_repository: PrivilegeRepository,
        audit_service: AuditService,
    ) -> None:
        self._repository = repository
        self._account_repository = account_repository
        self._privilege_repository = privilege_repository
        self._audit_service = audit_service

    def list_contexts(
        self, actor: UserAccount
    ) -> list[tuple[Course, list[CurriculumGrade]]]:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES, None)
        contexts: list[tuple[Course, list[CurriculumGrade]]] = []
        for course in self._repository.list_courses():
            if (
                persisted.profile is UserProfile.ADMINISTRADOR
                and course.administrative_status is AcademicCatalogState.INACTIVE
            ):
                continue
            if (
                persisted.profile is UserProfile.VALIDADOR
                and course.administrative_status is not AcademicCatalogState.ACTIVE
            ):
                continue
            if persisted.profile is UserProfile.VALIDADOR:
                assignment = self._repository.get_validator_course_assignment(
                    user_id=persisted.user_id, course_id=course.course_id
                )
                if assignment is None or not assignment.active:
                    continue
            elif persisted.profile is not UserProfile.ADMINISTRADOR:
                continue
            grades = [
                grade
                for grade in self._repository.list_grades(course.course_id)
                if grade.administrative_status is not AcademicCatalogState.INACTIVE
            ]
            if grades:
                contexts.append((course, grades))
        return contexts

    def publish(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        command: PublishAcademicRuleVersionCommand,
    ) -> AcademicRuleVersion:
        persisted = self._require_publisher(actor, course_id)
        effective_from = _utc(command.effective_from, "início da vigência")
        effective_to = (
            _utc(command.effective_to, "fim da vigência")
            if command.effective_to is not None
            else None
        )
        if effective_to is not None and effective_from >= effective_to:
            raise InvalidAcademicRuleVersionError(
                "O fim da vigência deve ser posterior ao início."
            )

        course = self._repository.get_course(course_id)
        grade = self._repository.get_grade(course_id, grade_id)
        if course is None or grade is None:
            raise AcademicRuleVersionNotFoundError(
                "Curso ou grade não encontrado no escopo informado."
            )
        categories = self._repository.list_categories(course_id, grade_id)
        rules = self._repository.list_rules(course_id, grade_id)
        requirements = self._repository.list_requirements(grade_id)
        content = self._build_publishable_content(
            course=course,
            grade=grade,
            categories=categories,
            rules=rules,
            requirements=requirements,
            effective_from=effective_from,
            effective_to=effective_to,
        )
        checksum = academic_rule_version_checksum(content)
        approved_at = datetime.now(UTC)
        try:
            return self._repository.create_rule_version(
                course_id=course_id,
                grade_id=grade_id,
                checksum=checksum,
                canonical_content=content,
                effective_from=effective_from,
                effective_to=effective_to,
                approved_by=persisted.user_id,
                approved_at=approved_at,
                audit_event=self._audit(
                    persisted,
                    action_type="ACADEMIC_RULE_VERSION_APPROVED",
                    entity_id=None,
                    course_id=course_id,
                    result="PENDING_ACTIVATION",
                ),
            )
        except AcademicRuleVersionConflictError:
            raise
        except Exception as exc:
            if exc.__class__.__name__ in {"UniqueViolation", "SerializationFailure"}:
                raise AcademicRuleVersionConflictError(
                    "A configuração já foi publicada ou mudou concorrentemente."
                ) from exc
            raise

    def list_versions(
        self, actor: UserAccount, *, course_id: str, grade_id: str
    ) -> list[AcademicRuleVersion]:
        self._require_reader(actor, course_id)
        grade = self._repository.get_grade(course_id, grade_id)
        if grade is None:
            raise AcademicRuleVersionNotFoundError("Grade não encontrada neste curso.")
        return self._repository.list_rule_versions(
            course_id=course_id, grade_id=grade_id
        )

    def activate(
        self,
        actor: UserAccount,
        *,
        course_id: str,
        grade_id: str,
        rule_version_id: str,
        expected_state_version: int,
    ) -> AcademicRuleVersion:
        persisted = self._require_activator(actor, course_id)
        if expected_state_version < 1:
            raise AcademicRuleVersionConflictError("Versão administrativa inválida.")
        if self._repository.get_grade(course_id, grade_id) is None:
            raise AcademicRuleVersionNotFoundError("Grade não encontrada neste curso.")
        activated_at = datetime.now(UTC)
        candidate = next(
            (
                version
                for version in self._repository.list_rule_versions(
                    course_id=course_id, grade_id=grade_id
                )
                if version.rule_version_id == rule_version_id
            ),
            None,
        )
        if candidate is None:
            raise AcademicRuleVersionNotFoundError(
                "Versão de regra não encontrada neste curso e grade."
            )
        if candidate.effective_from > activated_at:
            raise InvalidAcademicRuleVersionError(
                "A ativação só pode ocorrer a partir do início da vigência aprovada."
            )
        activated = self._repository.activate_rule_version(
            course_id=course_id,
            grade_id=grade_id,
            rule_version_id=rule_version_id,
            expected_state_version=expected_state_version,
            activated_by=persisted.user_id,
            activated_at=activated_at,
            audit_event=self._audit(
                persisted,
                action_type="ACADEMIC_RULE_VERSION_ACTIVATED",
                entity_id=rule_version_id,
                course_id=course_id,
                result="ACTIVE",
            ),
        )
        if activated is None:
            self._record_denial_or_conflict(
                persisted,
                course_id=course_id,
                reason="STALE_OR_INELIGIBLE_VERSION",
                result="CONFLICT",
            )
            raise AcademicRuleVersionConflictError(
                "A versão está obsoleta ou não está aguardando ativação."
            )
        return activated

    def configure_submission_deadline(
        self, actor: UserAccount, *, course_id: str,
        command: ConfigureSubmissionDeadlineCommand,
    ) -> SubmissionDeadlinePolicy:
        persisted = self._persisted_actor(actor)
        self._require_parameterizer(persisted, course_id)
        if command.months < 1 or command.months > 120:
            raise InvalidAcademicRuleVersionError(
                "O prazo deve estar entre 1 e 120 meses."
            )
        now = datetime.now(UTC)
        effective_from = _utc(command.effective_from, "inicio da vigencia") if command.effective_from else now
        return self._repository.configure_submission_deadline(
            course_id=course_id, months=command.months,
            effective_from=effective_from, configured_by=persisted.user_id,
            configured_at=now,
            audit_event=self._audit(
                persisted, action_type="SUBMISSION_DEADLINE_CONFIGURED",
                entity_id=None, course_id=course_id, result="SUCCESS",
            ),
        )

    def review(
        self, actor: UserAccount, *, course_id: str, grade_id: str,
        rule_version_id: str, expected_state_version: int,
        approve: bool, note: str | None,
    ) -> AcademicRuleVersion:
        persisted = self._require_publisher(actor, course_id)
        if not approve and not (note or "").strip():
            raise InvalidAcademicRuleVersionError(
                "Registre a pendencia para devolver a configuracao."
            )
        target = "PENDING_ACTIVATION" if approve else "CHANGES_REQUESTED"
        updated = self._repository.transition_rule_version(
            course_id=course_id, grade_id=grade_id,
            rule_version_id=rule_version_id,
            expected_state_version=expected_state_version,
            source_status="PENDING_REVIEW", target_status=target,
            actor_user_id=persisted.user_id, note=(note or "").strip() or None,
            audit_event=self._audit(
                persisted, action_type="ACADEMIC_RULE_VERSION_REVIEWED",
                entity_id=rule_version_id, course_id=course_id, result=target,
            ),
        )
        if updated is None:
            self._record_denial_or_conflict(
                persisted,
                course_id=course_id,
                reason="STALE_OR_INELIGIBLE_REVIEW",
                result="CONFLICT",
            )
            raise AcademicRuleVersionConflictError(
                "A configuracao mudou ou nao esta aguardando revisao."
            )
        return updated

    def inactivate(
        self, actor: UserAccount, *, course_id: str, grade_id: str,
        rule_version_id: str, expected_state_version: int,
    ) -> AcademicRuleVersion:
        persisted = self._require_inactivator(actor, course_id)
        updated = self._repository.transition_rule_version(
            course_id=course_id, grade_id=grade_id,
            rule_version_id=rule_version_id,
            expected_state_version=expected_state_version,
            source_status="ACTIVE", target_status="INACTIVE",
            actor_user_id=persisted.user_id, note=None,
            audit_event=self._audit(
                persisted, action_type="ACADEMIC_RULE_VERSION_INACTIVATED",
                entity_id=rule_version_id, course_id=course_id, result="INACTIVE",
            ),
        )
        if updated is None:
            raise AcademicRuleVersionConflictError(
                "A configuracao mudou ou nao esta ativa."
            )
        return updated

    def copy_to_new_course(
        self, actor: UserAccount, *, source_rule_version_id: str,
        destination_course_name: str, destination_course_code: str,
    ) -> AcademicRuleVersion:
        persisted = self._persisted_actor(actor)
        self._require_capability(
            persisted, Capability.MANAGE_COURSES_AND_GRADES, None
        )
        if persisted.profile is not UserProfile.ADMINISTRADOR:
            self._deny(persisted, None, "GLOBAL_ADMINISTRATOR_COPY_REQUIRED")
        name = destination_course_name.strip()
        code = destination_course_code.strip().upper()
        if not name or not code:
            raise InvalidAcademicRuleVersionError(
                "Informe nome e codigo do curso de destino."
            )
        return self._repository.deep_copy_rule_version(
            source_rule_version_id=source_rule_version_id,
            destination_course_name=name, destination_course_code=code,
            actor_user_id=persisted.user_id,
            audit_event=self._audit(
                persisted, action_type="COURSE_CONFIGURATION_COPIED",
                entity_id=source_rule_version_id, course_id="copy-destination",
                result="PENDING_REVIEW",
            ),
        )

    def _build_publishable_content(
        self,
        *,
        course: Course,
        grade: CurriculumGrade,
        categories: list[ActivityCategory],
        rules: list[CurricularRule],
        requirements: list[CurricularRequirement],
        effective_from: datetime,
        effective_to: datetime | None,
    ) -> dict[str, object]:
        if course.administrative_status is AcademicCatalogState.INACTIVE or grade.administrative_status is AcademicCatalogState.INACTIVE:
            raise InvalidAcademicRuleVersionError(
                "Curso e grade devem estar ativos para publicação da regra."
            )
        ac_requirements = [
            requirement
            for requirement in requirements
            if requirement.active
            and requirement.nature is CurricularRequirementNature.AC
            and requirement.required_hours > 0
        ]
        eligible_categories = [
            category
            for category in categories
            if category.nature is CurricularRequirementNature.AC
            and category.administrative_status is not AcademicCatalogState.INACTIVE
        ]
        eligible_rules = [
            rule
            for rule in rules
            if rule.nature is CurricularRequirementNature.AC
            and rule.administrative_status is not AcademicCatalogState.INACTIVE
        ]
        if not ac_requirements or not eligible_categories or not eligible_rules:
            raise InvalidAcademicRuleVersionError(
                "A configuração precisa de carga mínima AC, categoria e regra elegíveis."
            )
        category_ids = {category.category_id for category in eligible_categories}
        subcategory_ids = {
            (category.category_id, subcategory.subcategory_id)
            for category in eligible_categories
            for subcategory in category.subcategories
            if subcategory.administrative_status is not AcademicCatalogState.INACTIVE
        }
        for rule in eligible_rules:
            if rule.category_id not in category_ids:
                raise InvalidAcademicRuleVersionError(
                    "Uma regra referencia categoria ausente ou inativa."
                )
            if rule.subtype is not None and (rule.category_id, rule.subtype) not in subcategory_ids:
                raise InvalidAcademicRuleVersionError(
                    "Uma regra referencia subcategoria ausente ou inativa."
                )

        return {
            "schema_version": 1,
            "course": {"course_id": course.course_id, "code": course.code, "name": course.name},
            "grade": {"grade_id": grade.grade_id, "name": grade.name},
            "validity": {
                "effective_from": effective_from.isoformat(),
                "effective_to": effective_to.isoformat() if effective_to else None,
            },
            "requirements": [
                {
                    "nature": requirement.nature.value,
                    "required_hours": requirement.required_hours,
                    "mandatory": requirement.mandatory,
                }
                for requirement in sorted(ac_requirements, key=lambda item: item.requirement_id)
            ],
            "categories": [
                {
                    "category_id": category.category_id,
                    "name": category.name,
                    "description": category.description,
                    "requires_manual_review": category.requires_manual_review,
                    "subcategories": [
                        {
                            "subcategory_id": subcategory.subcategory_id,
                            "name": subcategory.name,
                            "description": subcategory.description,
                        }
                        for subcategory in sorted(
                            (
                                item
                                for item in category.subcategories
                                if item.administrative_status is not AcademicCatalogState.INACTIVE
                            ),
                            key=lambda item: item.subcategory_id,
                        )
                    ],
                }
                for category in sorted(eligible_categories, key=lambda item: item.category_id)
            ],
            "rules": [
                {
                    "rule_id": rule.rule_id,
                    "category_id": rule.category_id,
                    "subcategory_id": rule.subtype,
                    "nature": rule.nature.value,
                    "admission_year_start": rule.admission_year_start,
                    "admission_year_end": rule.admission_year_end,
                    "limit_type": rule.limit_type.value,
                    "limit_value": rule.limit_hours,
                    "limit_unit": rule.limit_unit.value,
                    "effective_from": rule.effective_from.isoformat() if rule.effective_from else None,
                    "effective_to": rule.effective_to.isoformat() if rule.effective_to else None,
                    "requires_formal_proof": rule.requires_formal_proof,
                    "requires_manual_review": rule.requires_manual_review,
                    "allows_unlisted": rule.allows_unlisted,
                }
                for rule in sorted(eligible_rules, key=lambda item: item.rule_id)
            ],
        }

    def _require_publisher(
        self, actor: UserAccount, course_id: str
    ) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES, course_id)
        course = self._repository.get_course(course_id)
        if course is None or course.administrative_status is not AcademicCatalogState.ACTIVE:
            self._deny(persisted, course_id, "COURSE_INACTIVE")
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny(persisted, course_id, "PUBLISHER_PROFILE_REQUIRED")
        assignment = self._repository.get_validator_course_assignment(
            user_id=persisted.user_id, course_id=course_id
        )
        if not _assignment_is_current(assignment):
            self._deny(persisted, course_id, "COURSE_SCOPE_NOT_ACTIVE")
        return persisted

    def _require_activator(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES, course_id)
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny(persisted, course_id, "VALIDATOR_ACTIVATION_REQUIRED")
        course = self._repository.get_course(course_id)
        if course is None or course.administrative_status is not AcademicCatalogState.ACTIVE:
            self._deny(persisted, course_id, "COURSE_INACTIVE")
        assignment = self._repository.get_validator_course_assignment(
            user_id=persisted.user_id, course_id=course_id
        )
        if not _assignment_is_current(assignment):
            self._deny(persisted, course_id, "COURSE_SCOPE_NOT_ACTIVE")
        return persisted

    def _require_inactivator(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PUBLISH_COURSE_RULES, course_id)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny(persisted, course_id, "INACTIVATOR_PROFILE_REQUIRED")
        assignment = self._repository.get_validator_course_assignment(
            user_id=persisted.user_id, course_id=course_id
        )
        if not _assignment_is_current(assignment):
            self._deny(persisted, course_id, "COURSE_SCOPE_NOT_ACTIVE")
        return persisted

    def _require_parameterizer(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        self._require_capability(persisted, Capability.PARAMETERIZE_COURSE_RULES, course_id)
        if persisted.profile is UserProfile.ADMINISTRADOR:
            return persisted
        if persisted.profile is not UserProfile.VALIDADOR:
            self._deny(persisted, course_id, "PARAMETERIZER_PROFILE_REQUIRED")
        assignment = self._repository.get_validator_course_assignment(
            user_id=persisted.user_id, course_id=course_id
        )
        if not _assignment_is_current(assignment) or not assignment.can_parameterize_rules:
            self._deny(persisted, course_id, "PARAMETERIZATION_SCOPE_NOT_ACTIVE")
        return persisted

    def _require_reader(self, actor: UserAccount, course_id: str) -> UserAccount:
        persisted = self._persisted_actor(actor)
        return self._require_publisher(persisted, course_id)

    def _persisted_actor(self, actor: UserAccount) -> UserAccount:
        persisted = self._account_repository.get(actor.user_id)
        if (
            persisted is None
            or persisted.user_id != actor.user_id
            or persisted.profile != actor.profile
            or not persisted.active
        ):
            self._deny(actor, None, "ACCOUNT_INACTIVE_OR_INCONSISTENT")
        return persisted

    def _require_capability(
        self, actor: UserAccount, capability: Capability, course_id: str | None
    ) -> None:
        grants = self._privilege_repository.list_active_capabilities(actor.user_id)
        decision = decide_authorization(
            AuthorizationRequest(
                actor=actor,
                required_capability=capability,
                granted_capabilities=grants,
            )
        )
        if decision is not AuthorizationDecision.ALLOW:
            self._deny(actor, course_id, "CAPABILITY_NOT_ACTIVE")

    def _deny(self, actor: UserAccount, course_id: str | None, reason: str) -> None:
        self._record_denial_or_conflict(
            actor, course_id=course_id, reason=reason, result="DENIED"
        )
        raise AcademicRuleVersionPermissionError(
            "Perfil, capacidade ou escopo insuficiente para esta operação."
        )

    def _record_denial_or_conflict(
        self,
        actor: UserAccount,
        *,
        course_id: str | None,
        reason: str,
        result: str,
    ) -> None:
        self._audit_service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type="ACADEMIC_RULE_VERSION_OPERATION_REFUSED",
                detail=(
                    f"entity=academic_rule_version;result={result};"
                    f"reason={reason};required_capability={Capability.PUBLISH_COURSE_RULES.value}"
                ),
                entity_type="academic_rule_version",
                entity_id=course_id or actor.user_id,
                course_id=course_id,
                result=result,
            )
        )

    def _audit(
        self,
        actor: UserAccount,
        *,
        action_type: str,
        entity_id: str | None,
        course_id: str,
        result: str,
    ) -> AuditEvent:
        return self._audit_service.prepare_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type=action_type,
                detail=(
                    f"entity=academic_rule_version;result={result};"
                    f"required_capability={Capability.PUBLISH_COURSE_RULES.value}"
                ),
                entity_type="academic_rule_version",
                entity_id=entity_id,
                course_id=course_id,
                result=result,
            )
        )


def _utc(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidAcademicRuleVersionError(f"Informe fuso horário no {field_name}.")
    return value.astimezone(UTC)


def _assignment_is_current(assignment: object | None) -> bool:
    now = datetime.now(UTC)
    return bool(
        assignment is not None
        and getattr(assignment, "active", False)
        and (
            getattr(assignment, "valid_from", None) is None
            or getattr(assignment, "valid_from") <= now
        )
        and (
            getattr(assignment, "valid_to", None) is None
            or getattr(assignment, "valid_to") > now
        )
    )
