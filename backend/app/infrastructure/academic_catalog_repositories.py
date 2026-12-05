from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Callable, TypeVar
from uuid import uuid4

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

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
    ActivityCategory,
    ActivitySubcategory,
    Course,
    CurricularRequirement,
    CurricularRequirementNature,
    CurricularRule,
    CurricularRuleLimitType,
    CurricularRuleLimitUnit,
    CurriculumGrade,
    CurriculumGradeSuccession,
    CurriculumGradeSuccessionEvent,
    GradeSuccessionState,
    SubmissionDeadlinePolicy,
    ValidatorCourseAssignment,
)
from backend.app.domain.audit import AuditEvent
from backend.app.infrastructure.audit_repositories import TransactionalAuditEventWriter
from backend.app.services.academic_catalog import (
    AcademicCatalogConflictError,
    AcademicGradeSuccessionDomainConflictError,
    AcademicGradeSuccessionUniquenessError,
    CategoryCommand,
    CourseCommand,
    GradeCommand,
    GradeSuccessionCommand,
    InvalidAcademicCatalogError,
    RequirementCommand,
    RuleCommand,
    SubcategoryCommand,
)
from backend.app.services.academic_rule_versions import (
    AcademicRuleVersionConflictError,
    academic_rule_version_checksum,
)
from backend.app.services.academic_activity_catalog import (
    AcademicActivityCatalogDomainConflictError,
    AcademicActivityCatalogUniquenessError,
    AcademicActivityCommand,
    AcademicActivityGlobalRuleCommand,
    AcademicActivityItemCommand,
    AcademicActivityVersionCommand,
    academic_activity_checksum,
)


T = TypeVar("T")


class PostgresAcademicCatalogRepository:
    def __init__(
        self,
        dsn: str,
        *,
        audit_event_writer: TransactionalAuditEventWriter,
    ) -> None:
        self._dsn = dsn
        self._audit_event_writer = audit_event_writer

    def list_courses(self) -> list[Course]:
        return self._query_many(
            """
            SELECT course_id, name, code, active, administrative_status, version,
                   created_by, updated_by, created_at, updated_at
            FROM sgi_courses
            ORDER BY LOWER(name), course_id
            """,
            {},
            self._course,
        )

    def get_course(self, course_id: str) -> Course | None:
        return self._query_one(
            """
            SELECT course_id, name, code, active, administrative_status, version,
                   created_by, updated_by, created_at, updated_at
            FROM sgi_courses
            WHERE course_id = %(course_id)s
            """,
            {"course_id": course_id},
            self._course,
        )

    def create_course(
        self, *, actor_user_id: str, command: CourseCommand, audit_event: AuditEvent
    ) -> Course:
        course_id = f"course-{uuid4()}"
        now = datetime.now(UTC)
        return self._mutate(
            query="""
                INSERT INTO sgi_courses (
                    course_id, name, code, active, administrative_status, version,
                    created_by, updated_by, created_at, updated_at
                ) VALUES (
                    %(course_id)s, %(name)s, %(code)s, FALSE, 'DRAFT', 1,
                    %(actor_user_id)s, %(actor_user_id)s, %(now)s, %(now)s
                )
                RETURNING course_id, name, code, active, administrative_status,
                          version, created_by, updated_by, created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "name": command.name,
                "code": command.code,
                "actor_user_id": actor_user_id,
                "now": now,
            },
            mapper=self._course,
            entity_type="COURSE",
            entity_id=course_id,
            course_id=course_id,
            grade_id=None,
            action="CREATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
        )

    def update_course(
        self,
        *,
        course_id: str,
        actor_user_id: str,
        expected_version: int,
        command: CourseCommand | None,
        inactivate: bool,
        audit_event: AuditEvent,
    ) -> Course | None:
        if command is None and not inactivate:
            raise InvalidAcademicCatalogError("Informe uma alteração de curso.")
        return self._mutate(
            query="""
                UPDATE sgi_courses
                SET name = COALESCE(%(name)s, name),
                    code = COALESCE(%(code)s, code),
                    active = CASE WHEN %(inactivate)s THEN FALSE ELSE active END,
                    administrative_status = CASE
                        WHEN %(inactivate)s THEN 'INACTIVE'
                        ELSE administrative_status
                    END,
                    version = version + 1,
                    updated_by = %(actor_user_id)s,
                    updated_at = %(now)s
                WHERE course_id = %(course_id)s AND version = %(expected_version)s
                RETURNING course_id, name, code, active, administrative_status,
                          version, created_by, updated_by, created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "name": command.name if command else None,
                "code": command.code if command else None,
                "inactivate": inactivate,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
                "now": datetime.now(UTC),
            },
            mapper=self._course,
            entity_type="COURSE",
            entity_id=course_id,
            course_id=course_id,
            grade_id=None,
            action="INACTIVATED" if inactivate else "UPDATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(course) AS state FROM sgi_courses AS course WHERE course_id = %(course_id)s FOR UPDATE",
        )

    def activate_course(
        self,
        *,
        course_id: str,
        actor_user_id: str,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> Course | None:
        """Activate only the administrative Course lifecycle state.

        Grades and pedagogical structures have their own approval lifecycle and
        must remain untouched by this administrative transition.
        """
        now = datetime.now(UTC)
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """SELECT course_id, name, code, active, administrative_status,
                                  version, created_by, updated_by, created_at, updated_at
                           FROM sgi_courses
                           WHERE course_id = %(course_id)s
                           FOR UPDATE""",
                        {"course_id": course_id},
                    )
                    course_row = cursor.fetchone()
                    if course_row is None:
                        return None
                    if int(course_row["version"]) != expected_version:
                        raise AcademicCatalogConflictError(
                            "A versão administrativa do curso foi alterada."
                        )
                    if course_row["administrative_status"] != "DRAFT":
                        raise InvalidAcademicCatalogError(
                            "Somente um curso em rascunho pode ser ativado."
                        )

                    update_values = {
                        "course_id": course_id,
                        "actor_user_id": actor_user_id,
                        "now": now,
                    }
                    cursor.execute(
                        """UPDATE sgi_courses
                           SET active = TRUE,
                               administrative_status = 'ACTIVE',
                               version = version + 1,
                               updated_by = %(actor_user_id)s,
                               updated_at = %(now)s
                           WHERE course_id = %(course_id)s
                           RETURNING course_id, name, code, active, administrative_status,
                                     version, created_by, updated_by, created_at, updated_at""",
                        update_values,
                    )
                    activated_row = cursor.fetchone()
                    cursor.execute(
                        """INSERT INTO sgi_academic_catalog_history (
                                 history_id, entity_type, entity_id, course_id, grade_id,
                                 action, version, actor_user_id, occurred_at,
                                 before_state, after_state
                           ) VALUES (
                                 %(history_id)s, 'COURSE', %(course_id)s, %(course_id)s, NULL,
                                 'UPDATED', %(version)s, %(actor_user_id)s, %(occurred_at)s,
                                 %(before_state)s, %(after_state)s
                           )""",
                        {
                            "history_id": str(uuid4()),
                            "course_id": course_id,
                            "version": int(activated_row["version"]),
                            "actor_user_id": actor_user_id,
                            "occurred_at": now,
                            "before_state": Jsonb(_json_state(course_row)),
                            "after_state": Jsonb(_json_state(activated_row)),
                        },
                    )
                self._audit_event_writer.append_event_in_transaction(audit_event, connection)
                connection.commit()
            return self._course(activated_row)
        except errors.UniqueViolation as exc:
            if entity_type in {
                "ACTIVITY",
                "ACTIVITY_VERSION",
                "ACTIVITY_ITEM",
                "ACTIVITY_RULE",
                "GLOBAL_RULE",
            }:
                raise AcademicActivityCatalogUniquenessError(
                    "Já existe um registro com estes identificadores no catálogo pedagógico."
                ) from exc
            raise AcademicCatalogConflictError(
                "Já existe um registro acadêmico com estes identificadores."
            ) from exc
        except (errors.ForeignKeyViolation, errors.CheckViolation) as exc:
            raise InvalidAcademicCatalogError(
                "As referências ou valores do catálogo acadêmico são inválidos."
            ) from exc

    def list_grades(self, course_id: str) -> list[CurriculumGrade]:
        return self._query_many(
            """
            SELECT grade_id, course_id, name, active, admission_year_start,
                   admission_year_end, administrative_status, version, created_by,
                   updated_by, created_at, updated_at
            FROM sgi_curriculum_grades
            WHERE course_id = %(course_id)s
            ORDER BY LOWER(name), grade_id
            """,
            {"course_id": course_id},
            self._grade,
        )

    def get_grade(self, course_id: str, grade_id: str) -> CurriculumGrade | None:
        return self._query_one(
            """
            SELECT grade_id, course_id, name, active, admission_year_start,
                   admission_year_end, administrative_status, version, created_by,
                   updated_by, created_at, updated_at
            FROM sgi_curriculum_grades
            WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
            """,
            {"course_id": course_id, "grade_id": grade_id},
            self._grade,
        )

    def list_grade_successions(
        self, *, course_id: str, source_grade_id: str
    ) -> list[CurriculumGradeSuccession]:
        return self._query_many(
            """
            SELECT succession.succession_id, succession.course_id,
                   succession.source_grade_id, source_grade.name AS source_grade_name,
                   succession.target_grade_id, target_grade.name AS target_grade_name,
                   succession.effective_from, succession.effective_to,
                   succession.source_reference, succession.active, succession.created_at,
                   succession.state, succession.state_version, succession.submitted_at,
                   succession.approved_by, succession.approved_at,
                   succession.inactivated_by, succession.inactivated_at,
                   succession.removed_by, succession.removed_at
            FROM sgi_curriculum_grade_successions AS succession
            JOIN sgi_curriculum_grades AS source_grade
              ON source_grade.grade_id = succession.source_grade_id
             AND source_grade.course_id = succession.course_id
            JOIN sgi_curriculum_grades AS target_grade
              ON target_grade.grade_id = succession.target_grade_id
             AND target_grade.course_id = succession.course_id
            WHERE succession.course_id = %(course_id)s
              AND succession.source_grade_id = %(source_grade_id)s
            ORDER BY succession.effective_from, succession.succession_id
            """,
            {"course_id": course_id, "source_grade_id": source_grade_id},
            self._succession,
        )

    def get_grade_succession(
        self, *, course_id: str, source_grade_id: str, succession_id: str
    ) -> CurriculumGradeSuccession | None:
        return self._query_one(
            """
            SELECT succession.succession_id, succession.course_id,
                   succession.source_grade_id, source_grade.name AS source_grade_name,
                   succession.target_grade_id, target_grade.name AS target_grade_name,
                   succession.effective_from, succession.effective_to,
                   succession.source_reference, succession.active, succession.created_at,
                   succession.state, succession.state_version, succession.submitted_at,
                   succession.approved_by, succession.approved_at,
                   succession.inactivated_by, succession.inactivated_at,
                   succession.removed_by, succession.removed_at
            FROM sgi_curriculum_grade_successions AS succession
            JOIN sgi_curriculum_grades AS source_grade
              ON source_grade.grade_id = succession.source_grade_id
             AND source_grade.course_id = succession.course_id
            JOIN sgi_curriculum_grades AS target_grade
              ON target_grade.grade_id = succession.target_grade_id
             AND target_grade.course_id = succession.course_id
            WHERE succession.course_id = %(course_id)s
              AND succession.source_grade_id = %(source_grade_id)s
              AND succession.succession_id = %(succession_id)s
            """,
            {
                "course_id": course_id,
                "source_grade_id": source_grade_id,
                "succession_id": succession_id,
            },
            self._succession,
        )

    def create_grade_succession(
        self,
        *,
        course_id: str,
        source_grade_id: str,
        command: GradeSuccessionCommand,
        actor_user_id: str,
        audit_event: AuditEvent,
    ) -> CurriculumGradeSuccession:
        succession_id = f"grade-succession-{uuid4()}"
        now = datetime.now(UTC)
        values = {
            "succession_id": succession_id,
            "course_id": course_id,
            "source_grade_id": source_grade_id,
            "target_grade_id": command.target_grade_id,
            "effective_from": command.effective_from,
            "effective_to": command.effective_to,
            "source_reference": command.source_reference,
            "now": now,
        }
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%(course_id)s, 0))",
                        {"course_id": course_id},
                    )
                    cursor.execute(
                        """
                        SELECT 1
                        FROM sgi_curriculum_grade_successions
                        WHERE course_id = %(course_id)s
                          AND source_grade_id = %(source_grade_id)s
                          AND target_grade_id = %(target_grade_id)s
                        LIMIT 1
                        """,
                        values,
                    )
                    if cursor.fetchone() is not None:
                        connection.rollback()
                        raise AcademicGradeSuccessionUniquenessError(
                            "A relação entre as Grades de origem e destino já existe."
                        )
                    cursor.execute(
                        """
                        WITH RECURSIVE reachable(grade_id) AS (
                            SELECT target_grade_id
                            FROM sgi_curriculum_grade_successions
                            WHERE course_id = %(course_id)s
                              AND source_grade_id = %(target_grade_id)s
                              AND state IN ('PREPARATION', 'SUBMITTED', 'APPROVED')
                            UNION
                            SELECT succession.target_grade_id
                            FROM sgi_curriculum_grade_successions AS succession
                            JOIN reachable
                              ON reachable.grade_id = succession.source_grade_id
                            WHERE succession.course_id = %(course_id)s
                              AND succession.state IN ('PREPARATION', 'SUBMITTED', 'APPROVED')
                        )
                        SELECT 1 FROM reachable
                        WHERE grade_id = %(source_grade_id)s
                        LIMIT 1
                        """,
                        values,
                    )
                    if cursor.fetchone() is not None:
                        connection.rollback()
                        raise AcademicGradeSuccessionDomainConflictError(
                            "A sucessão informada produziria um ciclo institucional."
                        )
                    cursor.execute(
                        """
                        INSERT INTO sgi_curriculum_grade_successions (
                            succession_id, course_id, source_grade_id, target_grade_id,
                            effective_from, effective_to, source_reference, active, created_at,
                            state, state_version
                        ) VALUES (
                            %(succession_id)s, %(course_id)s, %(source_grade_id)s,
                            %(target_grade_id)s, %(effective_from)s, %(effective_to)s,
                            %(source_reference)s, FALSE, %(now)s, 'PREPARATION', 1
                        )
                        RETURNING succession_id, course_id, source_grade_id,
                                  target_grade_id, effective_from, effective_to,
                                  source_reference, active, created_at, state, state_version
                        """,
                        values,
                    )
                    row = cursor.fetchone()
                    if row is None:
                        connection.rollback()
                        raise RuntimeError("A sucessão curricular não foi persistida.")
                    cursor.execute(
                        """
                        SELECT name FROM sgi_curriculum_grades
                        WHERE course_id = %(course_id)s AND grade_id = %(source_grade_id)s
                        """,
                        values,
                    )
                    row["source_grade_name"] = cursor.fetchone()["name"]
                    cursor.execute(
                        """
                        SELECT name FROM sgi_curriculum_grades
                        WHERE course_id = %(course_id)s AND grade_id = %(target_grade_id)s
                        """,
                        values,
                    )
                    row["target_grade_name"] = cursor.fetchone()["name"]
                    self._audit_event_writer.append_event_in_transaction(
                        replace(
                            audit_event,
                            entity_id=succession_id,
                            course_id=course_id,
                            detail=(
                                f"source_grade_id={source_grade_id};"
                                f"target_grade_id={command.target_grade_id};result=CREATED"
                            ),
                        ),
                        connection,
                    )
                    self._insert_succession_event(
                        cursor,
                        succession_id=succession_id,
                        course_id=course_id,
                        source_grade_id=source_grade_id,
                        target_grade_id=command.target_grade_id,
                        event_type="CREATED",
                        previous_state=None,
                        new_state="PREPARATION",
                        actor_user_id=actor_user_id,
                        state_version=1,
                        occurred_at=now,
                        snapshot={
                            "source_reference": command.source_reference,
                            "effective_from": command.effective_from.isoformat(),
                            "effective_to": command.effective_to.isoformat()
                            if command.effective_to
                            else None,
                        },
                    )
                    connection.commit()
            return self._succession(row)
        except errors.UniqueViolation as exc:
            raise AcademicGradeSuccessionUniquenessError(
                "A sucessão institucional informada já existe."
            ) from exc
        except (errors.ForeignKeyViolation, errors.CheckViolation) as exc:
            raise InvalidAcademicCatalogError(
                "As referências ou a vigência da sucessão institucional são inválidas."
            ) from exc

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
    ) -> CurriculumGradeSuccession | None:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT succession.*, source_grade.name AS source_grade_name,
                           target_grade.name AS target_grade_name
                    FROM sgi_curriculum_grade_successions AS succession
                    JOIN sgi_curriculum_grades AS source_grade
                      ON source_grade.grade_id = succession.source_grade_id
                     AND source_grade.course_id = succession.course_id
                    JOIN sgi_curriculum_grades AS target_grade
                      ON target_grade.grade_id = succession.target_grade_id
                     AND target_grade.course_id = succession.course_id
                    WHERE succession.succession_id = %(succession_id)s
                      AND succession.course_id = %(course_id)s
                      AND succession.source_grade_id = %(source_grade_id)s
                    FOR UPDATE
                    """,
                    {
                        "succession_id": succession_id,
                        "course_id": course_id,
                        "source_grade_id": source_grade_id,
                    },
                )
                current = cursor.fetchone()
                if current is None:
                    connection.rollback()
                    return None
                if (
                    str(current["state"]) != "PREPARATION"
                    or int(current["state_version"]) != expected_state_version
                ):
                    connection.rollback()
                    raise AcademicCatalogConflictError(
                        "Somente a versão atual de uma sucessão em PREPARATION pode ser configurada."
                    )
                before_snapshot = {
                    "target_grade_id": str(current["target_grade_id"]),
                    "effective_from": current["effective_from"].isoformat(),
                    "effective_to": current["effective_to"].isoformat()
                    if current["effective_to"]
                    else None,
                    "source_reference": str(current["source_reference"]),
                }
                cursor.execute(
                    """
                    UPDATE sgi_curriculum_grade_successions
                    SET effective_from = %(effective_from)s,
                        effective_to = %(effective_to)s,
                        source_reference = %(source_reference)s,
                        state_version = %(next_version)s
                    WHERE succession_id = %(succession_id)s
                      AND course_id = %(course_id)s
                      AND source_grade_id = %(source_grade_id)s
                      AND state = 'PREPARATION'
                      AND state_version = %(expected_version)s
                    RETURNING *
                    """,
                    {
                        "succession_id": succession_id,
                        "course_id": course_id,
                        "source_grade_id": source_grade_id,
                        "effective_from": command.effective_from,
                        "effective_to": command.effective_to,
                        "source_reference": command.source_reference,
                        "expected_version": expected_state_version,
                        "next_version": expected_state_version + 1,
                    },
                )
                updated = cursor.fetchone()
                if updated is None:
                    connection.rollback()
                    raise AcademicCatalogConflictError(
                        "A sucessão foi alterada por outra operação."
                    )
                after_snapshot = {
                    "target_grade_id": str(updated["target_grade_id"]),
                    "effective_from": updated["effective_from"].isoformat(),
                    "effective_to": updated["effective_to"].isoformat()
                    if updated["effective_to"]
                    else None,
                    "source_reference": str(updated["source_reference"]),
                }
                self._audit_event_writer.append_event_in_transaction(
                    replace(
                        audit_event,
                        entity_id=succession_id,
                        course_id=course_id,
                        detail=(
                            f"previous_state=PREPARATION;new_state=PREPARATION;"
                            f"state_version={expected_state_version + 1};result=CONFIGURED"
                        ),
                    ),
                    connection,
                )
                self._insert_succession_event(
                    cursor,
                    succession_id=succession_id,
                    course_id=course_id,
                    source_grade_id=source_grade_id,
                    target_grade_id=str(updated["target_grade_id"]),
                    event_type="CONFIGURED",
                    previous_state="PREPARATION",
                    new_state="PREPARATION",
                    actor_user_id=actor_user_id,
                    state_version=expected_state_version + 1,
                    occurred_at=now,
                    snapshot={"before": before_snapshot, "after": after_snapshot},
                )
                updated["source_grade_name"] = current["source_grade_name"]
                updated["target_grade_name"] = current["target_grade_name"]
            connection.commit()
        return self._succession(updated)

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
    ) -> CurriculumGradeSuccession | None:
        now = datetime.now(UTC)
        transitions = {
            "SUBMIT": ("PREPARATION", "SUBMITTED", "SUBMITTED"),
            # The existing V27 schema requires APPROVED rows to be active.
            # Keep approval non-material in SUBMITTED and reserve the
            # APPROVED/active=true transition for the explicit validator-only
            # ACTIVATE operation below.
            "APPROVE": ("SUBMITTED", "SUBMITTED", "APPROVED"),
            "ACTIVATE": ("SUBMITTED", "APPROVED", "APPROVED"),
            "REMOVE": ("PREPARATION", "REMOVED", "REMOVED"),
            "INACTIVATE": ("APPROVED", "INACTIVE", "INACTIVATED"),
        }
        if transition not in transitions:
            raise InvalidAcademicCatalogError("Transição de sucessão desconhecida.")
        previous_state, new_state, event_type = transitions[transition]
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT succession.*, source_grade.name AS source_grade_name,
                           target_grade.name AS target_grade_name
                    FROM sgi_curriculum_grade_successions AS succession
                    JOIN sgi_curriculum_grades AS source_grade
                      ON source_grade.grade_id = succession.source_grade_id
                     AND source_grade.course_id = succession.course_id
                    JOIN sgi_curriculum_grades AS target_grade
                      ON target_grade.grade_id = succession.target_grade_id
                     AND target_grade.course_id = succession.course_id
                    WHERE succession.succession_id = %(succession_id)s
                      AND succession.course_id = %(course_id)s
                      AND succession.source_grade_id = %(source_grade_id)s
                    FOR UPDATE
                    """,
                    {
                        "succession_id": succession_id,
                        "course_id": course_id,
                        "source_grade_id": source_grade_id,
                    },
                )
                current = cursor.fetchone()
                if current is None:
                    connection.rollback()
                    return None
                if (
                    int(current["state_version"]) != expected_state_version
                    or str(current["state"]) != previous_state
                ):
                    connection.rollback()
                    raise AcademicCatalogConflictError(
                        "A sucessão não está no estado esperado para esta transição."
                    )
                if transition == "APPROVE" and current["approved_by"] is not None:
                    connection.rollback()
                    raise AcademicCatalogConflictError(
                        "A sucessão já foi aprovada e aguarda ativação material."
                    )
                if transition == "ACTIVATE" and current["approved_by"] is None:
                    connection.rollback()
                    raise AcademicCatalogConflictError(
                        "Somente sucessões aprovadas podem ser ativadas."
                    )
                if transition == "ACTIVATE":
                    cursor.execute(
                        """
                        WITH RECURSIVE reachable(grade_id) AS (
                            SELECT target_grade_id
                            FROM sgi_curriculum_grade_successions
                            WHERE course_id = %(course_id)s
                              AND source_grade_id = %(target_grade_id)s
                              AND active = TRUE AND state = 'APPROVED'
                            UNION
                            SELECT succession.target_grade_id
                            FROM sgi_curriculum_grade_successions AS succession
                            JOIN reachable
                              ON reachable.grade_id = succession.source_grade_id
                            WHERE succession.course_id = %(course_id)s
                              AND succession.active = TRUE AND succession.state = 'APPROVED'
                        )
                        SELECT 1 FROM reachable
                        WHERE grade_id = %(source_grade_id)s
                        LIMIT 1
                        """,
                        current,
                    )
                    if cursor.fetchone() is not None:
                        connection.rollback()
                        raise AcademicGradeSuccessionDomainConflictError(
                            "A ativação da sucessão produziria um ciclo institucional."
                        )
                values = {
                    "succession_id": succession_id,
                    "course_id": course_id,
                    "actor_user_id": actor_user_id,
                    "expected_version": expected_state_version,
                    "next_version": expected_state_version + 1,
                    "now": now,
                }
                update_by_transition = {
                    "SUBMIT": """
                        SET state = 'SUBMITTED', state_version = %(next_version)s,
                            submitted_by = %(actor_user_id)s, submitted_at = %(now)s
                    """,
                    "APPROVE": """
                        SET state = 'SUBMITTED', active = FALSE,
                            state_version = %(next_version)s,
                            approved_by = %(actor_user_id)s, approved_at = %(now)s
                    """,
                    "ACTIVATE": """
                        SET state = 'APPROVED', active = TRUE,
                            state_version = %(next_version)s
                    """,
                    "REMOVE": """
                        SET state = 'REMOVED', active = FALSE,
                            state_version = %(next_version)s,
                            removed_by = %(actor_user_id)s, removed_at = %(now)s
                    """,
                    "INACTIVATE": """
                        SET state = 'INACTIVE', active = FALSE,
                            state_version = %(next_version)s,
                            inactivated_by = %(actor_user_id)s, inactivated_at = %(now)s
                    """,
                }
                cursor.execute(
                    f"""
                    UPDATE sgi_curriculum_grade_successions
                    {update_by_transition[transition]}
                    WHERE succession_id = %(succession_id)s
                      AND course_id = %(course_id)s
                      AND state_version = %(expected_version)s
                    RETURNING *
                    """,
                    values,
                )
                updated = cursor.fetchone()
                if updated is None:
                    connection.rollback()
                    raise AcademicCatalogConflictError(
                        "A sucessão foi alterada por outra operação."
                    )
                self._audit_event_writer.append_event_in_transaction(
                    replace(
                        audit_event,
                        entity_id=succession_id,
                        course_id=course_id,
                        detail=(
                            f"transition={transition};"
                            f"previous_state={previous_state};new_state={new_state};"
                            f"state_version={expected_state_version + 1};result=SUCCESS"
                        ),
                    ),
                    connection,
                )
                self._insert_succession_event(
                    cursor,
                    succession_id=succession_id,
                    course_id=course_id,
                    source_grade_id=str(current["source_grade_id"]),
                    target_grade_id=str(current["target_grade_id"]),
                    event_type=event_type,
                    previous_state=previous_state,
                    new_state=new_state,
                    actor_user_id=actor_user_id,
                    state_version=expected_state_version + 1,
                    occurred_at=now,
                    snapshot={
                        "transition": transition,
                        "source_reference": str(current["source_reference"]),
                        "effective_from": current["effective_from"].isoformat(),
                        "effective_to": current["effective_to"].isoformat()
                        if current["effective_to"]
                        else None,
                        "active": bool(updated["active"]),
                    },
                )
            connection.commit()
        updated["source_grade_name"] = current["source_grade_name"]
        updated["target_grade_name"] = current["target_grade_name"]
        return self._succession(updated)

    def list_grade_succession_events(
        self, *, course_id: str, source_grade_id: str, succession_id: str
    ) -> list[CurriculumGradeSuccessionEvent]:
        return self._query_many(
            """
            SELECT event_id, succession_id, course_id, source_grade_id, target_grade_id,
                   event_type, previous_state, new_state, snapshot, actor_user_id,
                   state_version, occurred_at
            FROM sgi_curriculum_grade_succession_events
            WHERE succession_id = %(succession_id)s
              AND course_id = %(course_id)s
              AND source_grade_id = %(source_grade_id)s
            ORDER BY occurred_at, state_version, event_id
            """,
            {
                "succession_id": succession_id,
                "course_id": course_id,
                "source_grade_id": source_grade_id,
            },
            self._succession_event,
        )

    @staticmethod
    def _insert_succession_event(
        cursor,
        *,
        succession_id: str,
        course_id: str,
        source_grade_id: str,
        target_grade_id: str,
        event_type: str,
        previous_state: str | None,
        new_state: str,
        snapshot: dict[str, object],
        actor_user_id: str,
        state_version: int,
        occurred_at: datetime,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO sgi_curriculum_grade_succession_events (
                event_id, succession_id, course_id, source_grade_id, target_grade_id,
                event_type, previous_state, new_state, snapshot, actor_user_id,
                state_version, occurred_at
            ) VALUES (
                %(event_id)s, %(succession_id)s, %(course_id)s, %(source_grade_id)s,
                %(target_grade_id)s, %(event_type)s, %(previous_state)s, %(new_state)s,
                %(snapshot)s, %(actor_user_id)s, %(state_version)s, %(occurred_at)s
            )
            """,
            {
                "event_id": f"grade-succession-event-{uuid4()}",
                "succession_id": succession_id,
                "course_id": course_id,
                "source_grade_id": source_grade_id,
                "target_grade_id": target_grade_id,
                "event_type": event_type,
                "previous_state": previous_state,
                "new_state": new_state,
                "snapshot": Jsonb(snapshot),
                "actor_user_id": actor_user_id,
                "state_version": state_version,
                "occurred_at": occurred_at,
            },
        )

    # V22/PO-002 aggregate -------------------------------------------------
    # These methods intentionally live beside the legacy catalog adapters so
    # callers can migrate one aggregate at a time without changing legacy
    # readers or their historical tables.

    def list_academic_activities(
        self, *, course_id: str, grade_id: str
    ) -> list[AcademicActivity]:
        return self._query_many(
            """
            SELECT activity_id, course_id, grade_id, name, description,
                   required_hours, state, created_by, created_at,
                   version, approved_by, approved_at
            FROM sgi_academic_activities
            WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
            ORDER BY LOWER(name), activity_id
            """,
            {"course_id": course_id, "grade_id": grade_id},
            self._activity,
        )

    def list_academic_activity_taxonomies(
        self, *, course_id: str
    ) -> list[AcademicActivityTaxonomy]:
        return self._query_many(
            """
            SELECT taxonomy_id, course_id, parent_taxonomy_id, name, active
            FROM sgi_academic_activity_taxonomies
            WHERE course_id = %(course_id)s AND active = TRUE
            ORDER BY parent_taxonomy_id NULLS FIRST, LOWER(name), taxonomy_id
            """,
            {"course_id": course_id},
            self._activity_taxonomy,
        )

    def get_academic_activity_taxonomy(
        self, *, course_id: str, taxonomy_id: str
    ) -> AcademicActivityTaxonomy | None:
        return self._query_one(
            """
            SELECT taxonomy_id, course_id, parent_taxonomy_id, name, active
            FROM sgi_academic_activity_taxonomies
            WHERE course_id = %(course_id)s AND taxonomy_id = %(taxonomy_id)s
            """,
            {"course_id": course_id, "taxonomy_id": taxonomy_id},
            self._activity_taxonomy,
        )

    def get_academic_activity(
        self, *, course_id: str, grade_id: str, activity_id: str
    ) -> AcademicActivity | None:
        return self._query_one(
            """
            SELECT activity_id, course_id, grade_id, name, description,
                   required_hours, state, created_by, created_at,
                   version, approved_by, approved_at
            FROM sgi_academic_activities
            WHERE activity_id = %(activity_id)s
              AND course_id = %(course_id)s AND grade_id = %(grade_id)s
            """,
            {"activity_id": activity_id, "course_id": course_id, "grade_id": grade_id},
            self._activity,
        )

    def create_academic_activity(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        command: AcademicActivityCommand,
        audit_event: AuditEvent,
    ) -> AcademicActivity:
        activity_id = f"activity-{uuid4()}"
        now = datetime.now(UTC)
        return self._mutate(
            query="""
                INSERT INTO sgi_academic_activities (
                    activity_id, course_id, grade_id, name, description,
                    required_hours, state, created_by, created_at, updated_at,
                    version
                ) VALUES (
                    %(activity_id)s, %(course_id)s, %(grade_id)s, %(name)s,
                    %(description)s, %(required_hours)s, 'DRAFT',
                    %(actor_user_id)s, %(now)s, %(now)s, 1
                )
                RETURNING activity_id, course_id, grade_id, name, description,
                          required_hours, state, created_by, created_at,
                          version, approved_by, approved_at
            """,
            values={
                "activity_id": activity_id,
                "course_id": course_id,
                "grade_id": grade_id,
                "name": command.name,
                "description": command.description,
                "required_hours": command.required_hours,
                "actor_user_id": actor_user_id,
                "now": now,
            },
            mapper=self._activity,
            entity_type="ACTIVITY",
            entity_id=activity_id,
            course_id=course_id,
            grade_id=grade_id,
            action="CREATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
        )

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
    ) -> AcademicActivity | None:
        if command is None and not inactivate:
            raise AcademicActivityCatalogDomainConflictError("Informe uma alteração da AC.")
        return self._mutate(
            query="""
                UPDATE sgi_academic_activities
                SET name = CASE WHEN %(has_command)s THEN %(name)s ELSE name END,
                    description = CASE WHEN %(has_command)s THEN %(description)s ELSE description END,
                    required_hours = CASE WHEN %(has_command)s THEN %(required_hours)s ELSE required_hours END,
                    state = CASE WHEN %(inactivate)s THEN 'INACTIVE' ELSE state END,
                    version = version + 1,
                    updated_at = %(now)s
                WHERE activity_id = %(activity_id)s
                  AND course_id = %(course_id)s AND grade_id = %(grade_id)s
                  AND version = %(expected_version)s
                  AND ((%(has_command)s AND state = 'DRAFT') OR %(inactivate)s)
                RETURNING activity_id, course_id, grade_id, name, description,
                          required_hours, state, created_by, created_at,
                          version, approved_by, approved_at
            """,
            values={
                "activity_id": activity_id,
                "course_id": course_id,
                "grade_id": grade_id,
                "name": command.name if command else None,
                "description": command.description if command else None,
                "required_hours": command.required_hours if command else None,
                "has_command": command is not None,
                "inactivate": inactivate,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
                "now": datetime.now(UTC),
            },
            mapper=self._activity,
            entity_type="ACTIVITY",
            entity_id=activity_id,
            course_id=course_id,
            grade_id=grade_id,
            action="INACTIVATED" if inactivate else "UPDATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(activity) AS state FROM sgi_academic_activities AS activity WHERE activity_id = %(activity_id)s FOR UPDATE",
        )

    def approve_academic_grade(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> CurriculumGrade | None:
        return self._mutate(
            query="""
                UPDATE sgi_curriculum_grades
                SET active = TRUE, administrative_status = 'ACTIVE',
                    version = version + 1, updated_by = %(actor_user_id)s,
                    updated_at = %(now)s
                WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                  AND administrative_status = 'DRAFT' AND version = %(expected_version)s
                RETURNING grade_id, course_id, name, active, admission_year_start,
                          admission_year_end, administrative_status, version,
                          created_by, updated_by, created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "grade_id": grade_id,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
                "now": datetime.now(UTC),
            },
            mapper=self._grade,
            entity_type="GRADE",
            entity_id=grade_id,
            course_id=course_id,
            grade_id=grade_id,
            action="APPROVED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(grade) AS state FROM sgi_curriculum_grades AS grade WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s FOR UPDATE",
        )

    def approve_academic_activity(
        self,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        actor_user_id: str,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> AcademicActivity | None:
        return self._mutate(
            query="""
                UPDATE sgi_academic_activities
                SET state = 'ACTIVE',
                    version = version + 1, approved_by = %(actor_user_id)s,
                    approved_at = %(now)s, updated_at = %(now)s
                WHERE activity_id = %(activity_id)s
                  AND course_id = %(course_id)s AND grade_id = %(grade_id)s
                  AND state = 'DRAFT' AND version = %(expected_version)s
                RETURNING activity_id, course_id, grade_id, name, description,
                          required_hours, state, created_by, created_at,
                          version, approved_by, approved_at
            """,
            values={
                "activity_id": activity_id,
                "course_id": course_id,
                "grade_id": grade_id,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
                "now": datetime.now(UTC),
            },
            mapper=self._activity,
            entity_type="ACTIVITY",
            entity_id=activity_id,
            course_id=course_id,
            grade_id=grade_id,
            action="APPROVED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(activity) AS state FROM sgi_academic_activities AS activity WHERE activity_id = %(activity_id)s FOR UPDATE",
        )

    def list_academic_activity_versions(
        self, *, course_id: str, grade_id: str, activity_id: str
    ) -> list[AcademicActivityVersion]:
        return self._query_many(
            """
            SELECT version_row.*
            FROM sgi_academic_activity_versions AS version_row
            INNER JOIN sgi_academic_activities AS activity
              ON activity.activity_id = version_row.activity_id
            WHERE activity.activity_id = %(activity_id)s
              AND activity.course_id = %(course_id)s AND activity.grade_id = %(grade_id)s
            ORDER BY version_row.version_number DESC
            """,
            {"activity_id": activity_id, "course_id": course_id, "grade_id": grade_id},
            self._activity_version,
        )

    def get_academic_activity_version(
        self, *, course_id: str, grade_id: str, activity_version_id: str
    ) -> AcademicActivityVersion | None:
        return self._query_one(
            """
            SELECT version_row.*
            FROM sgi_academic_activity_versions AS version_row
            INNER JOIN sgi_academic_activities AS activity
              ON activity.activity_id = version_row.activity_id
            WHERE version_row.activity_version_id = %(activity_version_id)s
              AND activity.course_id = %(course_id)s AND activity.grade_id = %(grade_id)s
            """,
            {
                "activity_version_id": activity_version_id,
                "course_id": course_id,
                "grade_id": grade_id,
            },
            self._activity_version,
        )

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
    ) -> AcademicActivityVersion:
        version_id = f"activity-version-{uuid4()}"
        now = datetime.now(UTC)
        return self._write_activity_version(
            version_id=version_id,
            course_id=course_id,
            grade_id=grade_id,
            activity_id=activity_id,
            actor_user_id=actor_user_id,
            effective_from=effective_from,
            effective_to=effective_to,
            canonical_content=canonical_content,
            items=items,
            global_rules=global_rules,
            now=now,
            audit_event=audit_event,
            action="CREATED",
        )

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
    ) -> AcademicActivityVersion | None:
        now = datetime.now(UTC)
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT * FROM sgi_academic_activity_versions
                        WHERE activity_version_id = %(version_id)s
                          AND activity_id = %(activity_id)s
                        FOR UPDATE
                        """,
                        {"version_id": activity_version_id, "activity_id": activity_id},
                    )
                    current = cursor.fetchone()
                    if current is None or current["status"] != "DRAFT" or int(current["state_version"]) != expected_state_version:
                        connection.rollback()
                        return None
                    self._delete_activity_content(cursor, activity_version_id)
                    self._insert_activity_content(cursor, activity_version_id, items, global_rules, now)
                    cursor.execute(
                        """
                        UPDATE sgi_academic_activity_versions
                        SET effective_from = %(effective_from)s,
                            effective_to = %(effective_to)s,
                            canonical_content = %(canonical_content)s,
                            checksum = %(checksum)s,
                            state_version = state_version + 1
                        WHERE activity_version_id = %(version_id)s
                        RETURNING *
                        """,
                        {
                            "version_id": activity_version_id,
                            "effective_from": effective_from,
                            "effective_to": effective_to,
                            "canonical_content": Jsonb(canonical_content),
                            "checksum": academic_activity_checksum(canonical_content),
                        },
                    )
                    row = cursor.fetchone()
                    if row is None:
                        connection.rollback()
                        return None
                    self._audit_event_writer.append_event_in_transaction(
                        replace(audit_event, entity_id=activity_version_id), connection
                    )
                connection.commit()
            return self._activity_version(row)
        except errors.UniqueViolation as exc:
            raise AcademicActivityCatalogUniquenessError(
                "Já existe uma versão com o mesmo número ou conteúdo nesta AC."
            ) from exc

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
    ) -> AcademicActivityVersion | None:
        now = datetime.now(UTC)
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    if target_status is AcademicActivityVersionStatus.ACTIVE:
                        cursor.execute(
                            """
                            UPDATE sgi_academic_activity_versions
                            SET status = 'SUPERSEDED', state_version = state_version + 1
                            WHERE activity_id = %(activity_id)s AND status = 'ACTIVE'
                            """,
                            {"activity_id": activity_id},
                        )
                    cursor.execute(
                        """
                        UPDATE sgi_academic_activity_versions
                        SET status = %(target_status)s, state_version = state_version + 1
                        WHERE activity_version_id = %(version_id)s
                          AND activity_id = %(activity_id)s
                          AND status = %(source_status)s
                          AND state_version = %(expected_state_version)s
                        RETURNING *
                        """,
                        {
                            "version_id": activity_version_id,
                            "activity_id": activity_id,
                            "source_status": source_status.value,
                            "target_status": target_status.value,
                            "expected_state_version": expected_state_version,
                        },
                    )
                    row = cursor.fetchone()
                    if row is None:
                        connection.rollback()
                        return None
                    self._audit_event_writer.append_event_in_transaction(
                        replace(audit_event, entity_id=activity_version_id), connection
                    )
                connection.commit()
            return self._activity_version(row)
        except errors.UniqueViolation as exc:
            raise AcademicActivityCatalogDomainConflictError(
                "A AC já possui outra versão ACTIVE."
            ) from exc

    def get_academic_activity_catalog(
        self, *, course_id: str, grade_id: str, activity_id: str, version_id: str | None
    ) -> AcademicActivityCatalog | None:
        activity = self.get_academic_activity(
            course_id=course_id, grade_id=grade_id, activity_id=activity_id
        )
        if activity is None:
            return None
        version = self.get_academic_activity_version(
            course_id=course_id,
            grade_id=grade_id,
            activity_version_id=version_id,
        ) if version_id else self._query_one(
            """
            SELECT version_row.*
            FROM sgi_academic_activity_versions AS version_row
            WHERE version_row.activity_id = %(activity_id)s AND version_row.status = 'ACTIVE'
            ORDER BY version_row.version_number DESC
            LIMIT 1
            """,
            {"activity_id": activity_id},
            self._activity_version,
        )
        if version is None:
            return AcademicActivityCatalog(activity, None, (), ())
        item_rows = self._raw_many(
            """
            SELECT item_id, activity_version_id, taxonomy_id, name, description
            FROM sgi_academic_activity_items
            WHERE activity_version_id = %(version_id)s
            ORDER BY item_id
            """,
            {"version_id": version.activity_version_id},
        )
        items: list[AcademicActivityItem] = []
        for item_row in item_rows:
            rule_rows = self._raw_many(
                """
                SELECT activity_rule_id, item_id, rule_kind, rule_content
                FROM sgi_academic_activity_rules
                WHERE item_id = %(item_id)s ORDER BY activity_rule_id
                """,
                {"item_id": item_row["item_id"]},
            )
            items.append(
                AcademicActivityItem(
                    item_id=str(item_row["item_id"]),
                    activity_version_id=str(item_row["activity_version_id"]),
                    taxonomy_id=str(item_row["taxonomy_id"]) if item_row.get("taxonomy_id") else None,
                    name=str(item_row["name"]),
                    description=str(item_row["description"]) if item_row.get("description") is not None else None,
                    rules=tuple(self._activity_rule(row) for row in rule_rows),
                )
            )
        global_rules = tuple(
            self._global_rule(row)
            for row in self._raw_many(
                """
                SELECT global_rule_id, activity_version_id, rule_kind, rule_content
                FROM sgi_academic_activity_global_rules
                WHERE activity_version_id = %(version_id)s ORDER BY global_rule_id
                """,
                {"version_id": version.activity_version_id},
            )
        )
        return AcademicActivityCatalog(activity, version, tuple(items), global_rules)

    def _write_activity_version(
        self,
        *,
        version_id: str,
        course_id: str,
        grade_id: str,
        activity_id: str,
        actor_user_id: str,
        effective_from: datetime,
        effective_to: datetime | None,
        canonical_content: dict[str, object],
        items: tuple[AcademicActivityItemCommand, ...],
        global_rules: tuple[AcademicActivityGlobalRuleCommand, ...],
        now: datetime,
        audit_event: AuditEvent,
        action: str,
    ) -> AcademicActivityVersion:
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT COALESCE(MAX(version_number), 0) + 1 AS next_version
                        FROM sgi_academic_activity_versions WHERE activity_id = %(activity_id)s
                        """,
                        {"activity_id": activity_id},
                    )
                    version_number = int(cursor.fetchone()["next_version"])
                    cursor.execute(
                        """
                        INSERT INTO sgi_academic_activity_versions (
                            activity_version_id, activity_id, version_number, status,
                            checksum, canonical_content, effective_from, effective_to,
                            authored_by, authored_at, state_version
                        ) VALUES (
                            %(version_id)s, %(activity_id)s, %(version_number)s, 'DRAFT',
                            %(checksum)s, %(canonical_content)s, %(effective_from)s,
                            %(effective_to)s, %(actor_user_id)s, %(now)s, 1
                        ) RETURNING *
                        """,
                        {
                            "version_id": version_id,
                            "activity_id": activity_id,
                            "version_number": version_number,
                            "checksum": academic_activity_checksum(canonical_content),
                            "canonical_content": Jsonb(canonical_content),
                            "effective_from": effective_from,
                            "effective_to": effective_to,
                            "actor_user_id": actor_user_id,
                            "now": now,
                        },
                    )
                    row = cursor.fetchone()
                    self._insert_activity_content(cursor, version_id, items, global_rules, now)
                    self._audit_event_writer.append_event_in_transaction(
                        replace(audit_event, entity_id=version_id), connection
                    )
                connection.commit()
            if row is None:
                raise RuntimeError("Failed to persist the academic activity version.")
            return self._activity_version(row)
        except errors.UniqueViolation as exc:
            raise AcademicActivityCatalogUniquenessError(
                "Já existe uma versão com o mesmo número ou conteúdo nesta AC."
            ) from exc
        except (errors.ForeignKeyViolation, errors.CheckViolation) as exc:
            raise AcademicActivityCatalogDomainConflictError(
                "O conteúdo da versão referencia dados inexistentes ou inválidos."
            ) from exc

    @staticmethod
    def _delete_activity_content(cursor, version_id: str) -> None:
        cursor.execute(
            """
            DELETE FROM sgi_academic_activity_rules
            WHERE item_id IN (
                SELECT item_id FROM sgi_academic_activity_items
                WHERE activity_version_id = %(version_id)s
            )
            """,
            {"version_id": version_id},
        )
        cursor.execute(
            "DELETE FROM sgi_academic_activity_global_rules WHERE activity_version_id = %(version_id)s",
            {"version_id": version_id},
        )
        cursor.execute(
            "DELETE FROM sgi_academic_activity_items WHERE activity_version_id = %(version_id)s",
            {"version_id": version_id},
        )

    @staticmethod
    def _insert_activity_content(cursor, version_id: str, items, global_rules, now: datetime) -> None:
        for item in items:
            item_id = f"activity-item-{uuid4()}"
            cursor.execute(
                """
                INSERT INTO sgi_academic_activity_items (
                    item_id, activity_version_id, taxonomy_id, name, description, created_at
                ) VALUES (%(item_id)s, %(version_id)s, %(taxonomy_id)s, %(name)s, %(description)s, %(now)s)
                """,
                {
                    "item_id": item_id,
                    "version_id": version_id,
                    "taxonomy_id": item.taxonomy_id,
                    "name": item.name,
                    "description": item.description,
                    "now": now,
                },
            )
            for rule in item.rules:
                cursor.execute(
                    """
                    INSERT INTO sgi_academic_activity_rules (
                        activity_rule_id, item_id, rule_kind, rule_content, created_at
                    ) VALUES (%(rule_id)s, %(item_id)s, %(rule_kind)s, %(rule_content)s, %(now)s)
                    """,
                    {
                        "rule_id": f"activity-rule-{uuid4()}",
                        "item_id": item_id,
                        "rule_kind": rule.rule_kind,
                        "rule_content": Jsonb(rule.rule_content),
                        "now": now,
                    },
                )
        for rule in global_rules:
            cursor.execute(
                """
                INSERT INTO sgi_academic_activity_global_rules (
                    global_rule_id, activity_version_id, rule_kind, rule_content, created_at
                ) VALUES (%(rule_id)s, %(version_id)s, %(rule_kind)s, %(rule_content)s, %(now)s)
                """,
                {
                    "rule_id": f"activity-global-rule-{uuid4()}",
                    "version_id": version_id,
                    "rule_kind": rule.rule_kind,
                    "rule_content": Jsonb(rule.rule_content),
                    "now": now,
                },
            )

    def create_grade(
        self,
        *,
        course_id: str,
        actor_user_id: str,
        command: GradeCommand,
        audit_event: AuditEvent,
    ) -> CurriculumGrade:
        grade_id = f"grade-{uuid4()}"
        now = datetime.now(UTC)
        return self._mutate(
            query="""
                INSERT INTO sgi_curriculum_grades (
                    grade_id, course_id, name, active, admission_year_start,
                    admission_year_end, administrative_status, version,
                    created_by, updated_by, created_at, updated_at
                ) VALUES (
                    %(grade_id)s, %(course_id)s, %(name)s, FALSE,
                    %(admission_year_start)s, %(admission_year_end)s, 'DRAFT', 1,
                    %(actor_user_id)s, %(actor_user_id)s, %(now)s, %(now)s
                )
                RETURNING grade_id, course_id, name, active, admission_year_start,
                          admission_year_end, administrative_status, version,
                          created_by, updated_by, created_at, updated_at
            """,
            values={
                "grade_id": grade_id,
                "course_id": course_id,
                "name": command.name,
                "admission_year_start": command.admission_year_start,
                "admission_year_end": command.admission_year_end,
                "actor_user_id": actor_user_id,
                "now": now,
            },
            mapper=self._grade,
            entity_type="GRADE",
            entity_id=grade_id,
            course_id=course_id,
            grade_id=grade_id,
            action="CREATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
        )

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
    ) -> CurriculumGrade | None:
        if command is None and not inactivate:
            raise InvalidAcademicCatalogError("Informe uma alteração de grade.")
        return self._mutate(
            query="""
                UPDATE sgi_curriculum_grades
                SET name = COALESCE(%(name)s, name),
                    admission_year_start = CASE WHEN %(has_command)s
                        THEN %(admission_year_start)s ELSE admission_year_start END,
                    admission_year_end = CASE WHEN %(has_command)s
                        THEN %(admission_year_end)s ELSE admission_year_end END,
                    active = CASE WHEN %(inactivate)s THEN FALSE ELSE active END,
                    administrative_status = CASE
                        WHEN %(inactivate)s THEN 'INACTIVE'
                        ELSE administrative_status
                    END,
                    version = version + 1,
                    updated_by = %(actor_user_id)s,
                    updated_at = %(now)s
                WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                  AND version = %(expected_version)s
                RETURNING grade_id, course_id, name, active, admission_year_start,
                          admission_year_end, administrative_status, version,
                          created_by, updated_by, created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "grade_id": grade_id,
                "name": command.name if command else None,
                "has_command": command is not None,
                "admission_year_start": command.admission_year_start if command else None,
                "admission_year_end": command.admission_year_end if command else None,
                "inactivate": inactivate,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
                "now": datetime.now(UTC),
            },
            mapper=self._grade,
            entity_type="GRADE",
            entity_id=grade_id,
            course_id=course_id,
            grade_id=grade_id,
            action="INACTIVATED" if inactivate else "UPDATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(grade) AS state FROM sgi_curriculum_grades AS grade WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s FOR UPDATE",
        )

    def list_categories(self, course_id: str, grade_id: str) -> list[ActivityCategory]:
        category_rows = self._raw_many(
            """
            SELECT category_id, course_id, grade_id, name, nature, description,
                   active, requires_manual_review, administrative_status, version,
                   created_by, updated_by, created_at, updated_at
            FROM sgi_activity_categories
            WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
            ORDER BY LOWER(name), category_id
            """,
            {"course_id": course_id, "grade_id": grade_id},
        )
        subcategory_rows = self._raw_many(
            """
            SELECT subcategory_id, course_id, grade_id, category_id, name,
                   description, active, administrative_status, version,
                   created_by, updated_by, created_at, updated_at
            FROM sgi_activity_subcategories
            WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
            ORDER BY category_id, LOWER(name), subcategory_id
            """,
            {"course_id": course_id, "grade_id": grade_id},
        )
        grouped: dict[str, list[ActivitySubcategory]] = {}
        for row in subcategory_rows:
            item = self._subcategory(row)
            grouped.setdefault(item.category_id, []).append(item)
        return [
            self._category(row, tuple(grouped.get(str(row["category_id"]), [])))
            for row in category_rows
        ]

    def get_category(
        self, course_id: str, grade_id: str, category_id: str
    ) -> ActivityCategory | None:
        return next(
            (
                item
                for item in self.list_categories(course_id, grade_id)
                if item.category_id == category_id
            ),
            None,
        )

    def create_category(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        command: CategoryCommand,
        audit_event: AuditEvent,
    ) -> ActivityCategory:
        category_id = f"cat-{uuid4()}"
        now = datetime.now(UTC)
        return self._mutate(
            query="""
                INSERT INTO sgi_activity_categories (
                    course_id, grade_id, category_id, name, nature, description,
                    active, requires_manual_review, administrative_status, version,
                    created_by, updated_by, created_at, updated_at
                ) VALUES (
                    %(course_id)s, %(grade_id)s, %(category_id)s, %(name)s, 'AC',
                    %(description)s, FALSE, %(requires_manual_review)s, 'DRAFT', 1,
                    %(actor_user_id)s, %(actor_user_id)s, %(now)s, %(now)s
                )
                RETURNING category_id, course_id, grade_id, name, nature,
                          description, active, requires_manual_review,
                          administrative_status, version, created_by, updated_by,
                          created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "grade_id": grade_id,
                "category_id": category_id,
                "name": command.name,
                "description": command.description,
                "requires_manual_review": command.requires_manual_review,
                "actor_user_id": actor_user_id,
                "now": now,
            },
            mapper=lambda row: self._category(row, ()),
            entity_type="CATEGORY",
            entity_id=category_id,
            course_id=course_id,
            grade_id=grade_id,
            action="CREATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
        )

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
    ) -> ActivityCategory | None:
        if command is None and not inactivate and not activate:
            raise InvalidAcademicCatalogError("Informe uma alteração de categoria.")
        return self._mutate(
            query="""
                UPDATE sgi_activity_categories
                SET name = COALESCE(%(name)s, name),
                    description = CASE WHEN %(has_command)s
                        THEN %(description)s ELSE description END,
                    requires_manual_review = CASE WHEN %(has_command)s
                        THEN %(requires_manual_review)s ELSE requires_manual_review END,
                    active = CASE WHEN %(activate)s THEN TRUE WHEN %(inactivate)s THEN FALSE ELSE active END,
                    administrative_status = CASE
                        WHEN %(activate)s THEN 'ACTIVE'
                        WHEN %(inactivate)s THEN 'INACTIVE'
                        ELSE administrative_status
                    END,
                    version = version + 1,
                    updated_by = %(actor_user_id)s,
                    updated_at = %(now)s
                WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                  AND category_id = %(category_id)s AND nature = 'AC'
                  AND version = %(expected_version)s
                RETURNING category_id, course_id, grade_id, name, nature,
                          description, active, requires_manual_review,
                          administrative_status, version, created_by, updated_by,
                          created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "grade_id": grade_id,
                "category_id": category_id,
                "name": command.name if command else None,
                "has_command": command is not None,
                "description": command.description if command else None,
                "requires_manual_review": command.requires_manual_review if command else False,
                "inactivate": inactivate,
                "activate": activate,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
                "now": datetime.now(UTC),
            },
            mapper=lambda row: self._category(row, ()),
            entity_type="CATEGORY",
            entity_id=category_id,
            course_id=course_id,
            grade_id=grade_id,
            action="ACTIVATED" if activate else ("INACTIVATED" if inactivate else "UPDATED"),
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(category) AS state FROM sgi_activity_categories AS category WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s AND category_id = %(category_id)s FOR UPDATE",
        )

    def get_subcategory(
        self,
        course_id: str,
        grade_id: str,
        category_id: str,
        subcategory_id: str,
    ) -> ActivitySubcategory | None:
        return self._query_one(
            """
            SELECT subcategory_id, course_id, grade_id, category_id, name,
                   description, active, administrative_status, version,
                   created_by, updated_by, created_at, updated_at
            FROM sgi_activity_subcategories
            WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
              AND category_id = %(category_id)s
              AND subcategory_id = %(subcategory_id)s
            """,
            {
                "course_id": course_id,
                "grade_id": grade_id,
                "category_id": category_id,
                "subcategory_id": subcategory_id,
            },
            self._subcategory,
        )

    def create_subcategory(
        self,
        *,
        course_id: str,
        grade_id: str,
        category_id: str,
        actor_user_id: str,
        command: SubcategoryCommand,
        audit_event: AuditEvent,
    ) -> ActivitySubcategory:
        subcategory_id = f"subcat-{uuid4()}"
        now = datetime.now(UTC)
        return self._mutate(
            query="""
                INSERT INTO sgi_activity_subcategories (
                    course_id, grade_id, category_id, subcategory_id, name,
                    description, active, administrative_status, version,
                    created_by, updated_by, created_at, updated_at
                ) VALUES (
                    %(course_id)s, %(grade_id)s, %(category_id)s,
                    %(subcategory_id)s, %(name)s, %(description)s, FALSE,
                    'DRAFT', 1, %(actor_user_id)s, %(actor_user_id)s,
                    %(now)s, %(now)s
                )
                RETURNING subcategory_id, course_id, grade_id, category_id, name,
                          description, active, administrative_status, version,
                          created_by, updated_by, created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "grade_id": grade_id,
                "category_id": category_id,
                "subcategory_id": subcategory_id,
                "name": command.name,
                "description": command.description,
                "actor_user_id": actor_user_id,
                "now": now,
            },
            mapper=self._subcategory,
            entity_type="SUBCATEGORY",
            entity_id=subcategory_id,
            course_id=course_id,
            grade_id=grade_id,
            action="CREATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
        )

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
    ) -> ActivitySubcategory | None:
        if command is None and not inactivate and not activate:
            raise InvalidAcademicCatalogError("Informe uma alteração de subcategoria.")
        return self._mutate(
            query="""
                UPDATE sgi_activity_subcategories
                SET name = COALESCE(%(name)s, name),
                    description = CASE WHEN %(has_command)s
                        THEN %(description)s ELSE description END,
                    active = CASE WHEN %(activate)s THEN TRUE WHEN %(inactivate)s THEN FALSE ELSE active END,
                    administrative_status = CASE
                        WHEN %(activate)s THEN 'ACTIVE'
                        WHEN %(inactivate)s THEN 'INACTIVE'
                        ELSE administrative_status
                    END,
                    version = version + 1,
                    updated_by = %(actor_user_id)s,
                    updated_at = %(now)s
                WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                  AND category_id = %(category_id)s
                  AND subcategory_id = %(subcategory_id)s
                  AND version = %(expected_version)s
                RETURNING subcategory_id, course_id, grade_id, category_id, name,
                          description, active, administrative_status, version,
                          created_by, updated_by, created_at, updated_at
            """,
            values={
                "course_id": course_id,
                "grade_id": grade_id,
                "category_id": category_id,
                "subcategory_id": subcategory_id,
                "name": command.name if command else None,
                "has_command": command is not None,
                "description": command.description if command else None,
                "inactivate": inactivate,
                "activate": activate,
                "expected_version": expected_version,
                "actor_user_id": actor_user_id,
                "now": datetime.now(UTC),
            },
            mapper=self._subcategory,
            entity_type="SUBCATEGORY",
            entity_id=subcategory_id,
            course_id=course_id,
            grade_id=grade_id,
            action="ACTIVATED" if activate else ("INACTIVATED" if inactivate else "UPDATED"),
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(subcategory) AS state FROM sgi_activity_subcategories AS subcategory WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s AND category_id = %(category_id)s AND subcategory_id = %(subcategory_id)s FOR UPDATE",
        )

    def list_rules(self, course_id: str, grade_id: str) -> list[CurricularRule]:
        return self._query_many(
            self._rule_select(
                "WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s "
                "ORDER BY category_id, subtype NULLS FIRST, limit_type, rule_id"
            ),
            {"course_id": course_id, "grade_id": grade_id},
            self._rule,
        )

    def get_rule(self, course_id: str, grade_id: str, rule_id: str) -> CurricularRule | None:
        return self._query_one(
            self._rule_select(
                "WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s "
                "AND rule_id = %(rule_id)s"
            ),
            {"course_id": course_id, "grade_id": grade_id, "rule_id": rule_id},
            self._rule,
        )

    def create_rule(
        self,
        *,
        course_id: str,
        grade_id: str,
        actor_user_id: str,
        command: RuleCommand,
        audit_event: AuditEvent,
    ) -> CurricularRule:
        rule_id = f"rule-{uuid4()}"
        now = datetime.now(UTC)
        values = self._rule_values(
            command,
            course_id=course_id,
            grade_id=grade_id,
            rule_id=rule_id,
            actor_user_id=actor_user_id,
            now=now,
        )
        return self._mutate(
            query="""
                INSERT INTO sgi_curricular_rules (
                    rule_id, course_id, grade_id, nature, category_id, subtype,
                    admission_year_start, admission_year_end, limit_type,
                    limit_hours, limit_unit, requires_formal_proof,
                    allows_unlisted, active, effective_from, effective_to,
                    requires_manual_review, administrative_status, version,
                    created_by, updated_by, created_at, updated_at
                ) VALUES (
                    %(rule_id)s, %(course_id)s, %(grade_id)s, 'AC',
                    %(category_id)s, %(subcategory_id)s, %(admission_year_start)s,
                    %(admission_year_end)s, %(limit_type)s, %(limit_value)s,
                    %(limit_unit)s, %(requires_formal_proof)s,
                    %(allows_unlisted)s, FALSE, %(effective_from)s,
                    %(effective_to)s, %(requires_manual_review)s, 'DRAFT', 1,
                    %(actor_user_id)s, %(actor_user_id)s, %(now)s, %(now)s
                )
                RETURNING rule_id, course_id, grade_id, nature, category_id,
                          subtype, admission_year_start, admission_year_end,
                          limit_type, limit_hours, limit_unit,
                          requires_formal_proof, allows_unlisted, active,
                          effective_from, effective_to, requires_manual_review,
                          administrative_status, version, created_by, updated_by,
                          created_at, updated_at
            """,
            values=values,
            mapper=self._rule,
            entity_type="RULE",
            entity_id=rule_id,
            course_id=course_id,
            grade_id=grade_id,
            action="CREATED",
            actor_user_id=actor_user_id,
            audit_event=audit_event,
        )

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
    ) -> CurricularRule | None:
        if command is None and not inactivate and not activate:
            raise InvalidAcademicCatalogError("Informe uma alteração de regra.")
        values = self._rule_values(
            command,
            course_id=course_id,
            grade_id=grade_id,
            rule_id=rule_id,
            actor_user_id=actor_user_id,
            now=datetime.now(UTC),
        ) if command else {
            "course_id": course_id,
            "grade_id": grade_id,
            "rule_id": rule_id,
            "actor_user_id": actor_user_id,
            "now": datetime.now(UTC),
            "category_id": None,
            "subcategory_id": None,
            "admission_year_start": None,
            "admission_year_end": None,
            "limit_type": None,
            "limit_value": None,
            "limit_unit": None,
            "requires_formal_proof": None,
            "allows_unlisted": None,
            "effective_from": None,
            "effective_to": None,
            "requires_manual_review": None,
        }
        values.update(
            {
                "has_command": command is not None,
                "inactivate": inactivate,
                "activate": activate,
                "expected_version": expected_version,
            }
        )
        return self._mutate(
            query="""
                UPDATE sgi_curricular_rules
                SET category_id = CASE WHEN %(has_command)s THEN %(category_id)s ELSE category_id END,
                    subtype = CASE WHEN %(has_command)s THEN %(subcategory_id)s ELSE subtype END,
                    admission_year_start = CASE WHEN %(has_command)s THEN %(admission_year_start)s ELSE admission_year_start END,
                    admission_year_end = CASE WHEN %(has_command)s THEN %(admission_year_end)s ELSE admission_year_end END,
                    limit_type = CASE WHEN %(has_command)s THEN %(limit_type)s ELSE limit_type END,
                    limit_hours = CASE WHEN %(has_command)s THEN %(limit_value)s ELSE limit_hours END,
                    limit_unit = CASE WHEN %(has_command)s THEN %(limit_unit)s ELSE limit_unit END,
                    requires_formal_proof = CASE WHEN %(has_command)s THEN %(requires_formal_proof)s ELSE requires_formal_proof END,
                    allows_unlisted = CASE WHEN %(has_command)s THEN %(allows_unlisted)s ELSE allows_unlisted END,
                    effective_from = CASE WHEN %(has_command)s THEN %(effective_from)s ELSE effective_from END,
                    effective_to = CASE WHEN %(has_command)s THEN %(effective_to)s ELSE effective_to END,
                    requires_manual_review = CASE WHEN %(has_command)s THEN %(requires_manual_review)s ELSE requires_manual_review END,
                    active = CASE WHEN %(activate)s THEN TRUE WHEN %(inactivate)s THEN FALSE ELSE active END,
                    administrative_status = CASE WHEN %(activate)s THEN 'ACTIVE' WHEN %(inactivate)s THEN 'INACTIVE' ELSE administrative_status END,
                    version = version + 1,
                    updated_by = %(actor_user_id)s,
                    updated_at = %(now)s
                WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                  AND rule_id = %(rule_id)s AND nature = 'AC'
                  AND version = %(expected_version)s
                RETURNING rule_id, course_id, grade_id, nature, category_id,
                          subtype, admission_year_start, admission_year_end,
                          limit_type, limit_hours, limit_unit,
                          requires_formal_proof, allows_unlisted, active,
                          effective_from, effective_to, requires_manual_review,
                          administrative_status, version, created_by, updated_by,
                          created_at, updated_at
            """,
            values=values,
            mapper=self._rule,
            entity_type="RULE",
            entity_id=rule_id,
            course_id=course_id,
            grade_id=grade_id,
            action="ACTIVATED" if activate else ("INACTIVATED" if inactivate else "UPDATED"),
            actor_user_id=actor_user_id,
            audit_event=audit_event,
            before_query="SELECT to_jsonb(rule) AS state FROM sgi_curricular_rules AS rule WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s AND rule_id = %(rule_id)s FOR UPDATE",
        )

    def get_validator_course_assignment(
        self, *, user_id: str, course_id: str
    ) -> ValidatorCourseAssignment | None:
        return self._query_one(
            """
            SELECT assignment_id, user_id, course_id, can_parameterize_rules,
                   active, created_at, updated_at, valid_from, valid_to
            FROM sgi_validator_courses
            WHERE user_id = %(user_id)s AND course_id = %(course_id)s
            """,
            {"user_id": user_id, "course_id": course_id},
            self._assignment,
        )

    def list_requirements(self, grade_id: str) -> list[CurricularRequirement]:
        return self._query_many(
            """
            SELECT requirement_id, grade_id, nature, required_hours, mandatory, active
            FROM sgi_curricular_requirements
            WHERE grade_id = %(grade_id)s
            ORDER BY requirement_id
            """,
            {"grade_id": grade_id},
            self._requirement,
        )

    def get_requirement(
        self, grade_id: str, requirement_id: str
    ) -> CurricularRequirement | None:
        return self._query_one(
            """
            SELECT requirement_id, grade_id, nature, required_hours, mandatory, active
            FROM sgi_curricular_requirements
            WHERE grade_id = %(grade_id)s AND requirement_id = %(requirement_id)s
            """,
            {"grade_id": grade_id, "requirement_id": requirement_id},
            self._requirement,
        )

    def create_requirement(
        self,
        *,
        grade_id: str,
        actor_user_id: str,
        command: RequirementCommand,
        audit_event: AuditEvent,
    ) -> CurricularRequirement:
        requirement_id = f"requirement-{uuid4()}"
        now = datetime.now(UTC)
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO sgi_curricular_requirements (
                            requirement_id, grade_id, nature, required_hours,
                            mandatory, active, created_at, updated_at
                        ) VALUES (
                            %(requirement_id)s, %(grade_id)s, %(nature)s,
                            %(required_hours)s, %(mandatory)s, FALSE,
                            %(now)s, %(now)s
                        )
                        RETURNING requirement_id, grade_id, nature, required_hours,
                                  mandatory, active
                        """,
                        {
                            "requirement_id": requirement_id,
                            "grade_id": grade_id,
                            "nature": command.nature.value,
                            "required_hours": command.required_hours,
                            "mandatory": command.mandatory,
                            "now": now,
                        },
                    )
                    row = cursor.fetchone()
                    if row is None:
                        connection.rollback()
                        raise InvalidAcademicCatalogError(
                            "Não foi possível criar o requisito curricular AC."
                        )
                self._audit_event_writer.append_event_in_transaction(
                    replace(
                        audit_event,
                        entity_id=requirement_id,
                    ),
                    connection,
                )
                connection.commit()
            return self._requirement(row)
        except errors.UniqueViolation as exc:
            raise AcademicCatalogConflictError(
                "Já existe um requisito curricular desta natureza para a grade."
            ) from exc
        except (errors.ForeignKeyViolation, errors.CheckViolation) as exc:
            raise InvalidAcademicCatalogError(
                "A grade ou os valores do requisito curricular são inválidos."
            ) from exc

    def set_requirement_active(
        self,
        *,
        grade_id: str,
        requirement_id: str,
        actor_user_id: str,
        active: bool,
        audit_event: AuditEvent,
    ) -> CurricularRequirement | None:
        del actor_user_id
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_curricular_requirements
                    SET active = %(active)s, updated_at = %(now)s
                    WHERE grade_id = %(grade_id)s
                      AND requirement_id = %(requirement_id)s
                      AND nature = 'AC'
                    RETURNING requirement_id, grade_id, nature, required_hours,
                              mandatory, active
                    """,
                    {
                        "grade_id": grade_id,
                        "requirement_id": requirement_id,
                        "active": active,
                        "now": now,
                    },
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    return None
            self._audit_event_writer.append_event_in_transaction(
                replace(audit_event, entity_id=requirement_id),
                connection,
            )
            connection.commit()
        return self._requirement(row)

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
    ) -> AcademicRuleVersion:
        rule_version_id = f"rule-version-{uuid4()}"
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT grade_id
                        FROM sgi_curriculum_grades
                        WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                        FOR UPDATE
                        """,
                        {"course_id": course_id, "grade_id": grade_id},
                    )
                    if cursor.fetchone() is None:
                        raise InvalidAcademicCatalogError(
                            "Curso ou grade não existe para a publicação."
                        )
                    cursor.execute(
                        """
                        SELECT COALESCE(MAX(version_number), 0) + 1 AS next_version
                        FROM sgi_academic_rule_versions
                        WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                        """,
                        {"course_id": course_id, "grade_id": grade_id},
                    )
                    version_number = int(cursor.fetchone()["next_version"])
                    cursor.execute(
                        """
                        INSERT INTO sgi_academic_rule_versions (
                            rule_version_id, course_id, grade_id, version_number,
                            checksum, canonical_content, effective_from, effective_to,
                            status, state_version, approved_by, approved_at, created_at
                        ) VALUES (
                            %(rule_version_id)s, %(course_id)s, %(grade_id)s,
                            %(version_number)s, %(checksum)s, %(canonical_content)s,
                            %(effective_from)s, %(effective_to)s,
                            'PENDING_ACTIVATION', 1, %(approved_by)s, %(approved_at)s,
                            %(approved_at)s
                        )
                        RETURNING *
                        """,
                        {
                            "rule_version_id": rule_version_id,
                            "course_id": course_id,
                            "grade_id": grade_id,
                            "version_number": version_number,
                            "checksum": checksum,
                            "canonical_content": Jsonb(canonical_content),
                            "effective_from": effective_from,
                            "effective_to": effective_to,
                            "approved_by": approved_by,
                            "approved_at": approved_at,
                        },
                    )
                    row = cursor.fetchone()
                self._audit_event_writer.append_event_in_transaction(
                    replace(audit_event, entity_id=rule_version_id, course_id=course_id),
                    connection,
                )
                connection.commit()
            return self._rule_version(row)
        except errors.UniqueViolation as exc:
            raise AcademicRuleVersionConflictError(
                "Esta configuração e vigência já possuem versão publicada."
            ) from exc

    def list_rule_versions(
        self, *, course_id: str, grade_id: str
    ) -> list[AcademicRuleVersion]:
        return self._query_many(
            """
            SELECT *
            FROM sgi_academic_rule_versions
            WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
            ORDER BY version_number DESC
            """,
            {"course_id": course_id, "grade_id": grade_id},
            self._rule_version,
        )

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
    ) -> AcademicRuleVersion | None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT rule_version_id
                    FROM sgi_academic_rule_versions
                    WHERE rule_version_id = %(rule_version_id)s
                      AND course_id = %(course_id)s AND grade_id = %(grade_id)s
                      AND status = 'PENDING_ACTIVATION'
                      AND approved_by IS NOT NULL AND approved_at IS NOT NULL
                      AND state_version = %(expected_state_version)s
                    FOR UPDATE
                    """,
                    {
                        "rule_version_id": rule_version_id,
                        "course_id": course_id,
                        "grade_id": grade_id,
                        "expected_state_version": expected_state_version,
                    },
                )
                if cursor.fetchone() is None:
                    connection.rollback()
                    return None
                cursor.execute(
                    """
                    UPDATE sgi_academic_rule_versions
                    SET status = 'SUPERSEDED', state_version = state_version + 1,
                        superseded_at = %(activated_at)s
                    WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                      AND status = 'ACTIVE'
                    """,
                    {
                        "course_id": course_id,
                        "grade_id": grade_id,
                        "activated_at": activated_at,
                    },
                )
                cursor.execute(
                    """
                    UPDATE sgi_academic_rule_versions
                    SET status = 'ACTIVE', state_version = state_version + 1,
                        activated_by = %(activated_by)s, activated_at = %(activated_at)s
                    WHERE rule_version_id = %(rule_version_id)s
                      AND course_id = %(course_id)s AND grade_id = %(grade_id)s
                      AND status = 'PENDING_ACTIVATION'
                      AND approved_by IS NOT NULL AND approved_at IS NOT NULL
                      AND state_version = %(expected_state_version)s
                    RETURNING *
                    """,
                    {
                        "rule_version_id": rule_version_id,
                        "course_id": course_id,
                        "grade_id": grade_id,
                        "expected_state_version": expected_state_version,
                        "activated_by": activated_by,
                        "activated_at": activated_at,
                    },
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    return None
            self._audit_event_writer.append_event_in_transaction(
                replace(audit_event, entity_id=rule_version_id, course_id=course_id),
                connection,
            )
            connection.commit()
        return self._rule_version(row)

    def configure_submission_deadline(
        self, *, course_id: str, months: int, effective_from: datetime,
        configured_by: str, configured_at: datetime, audit_event: AuditEvent,
    ) -> SubmissionDeadlinePolicy:
        policy_id = f"deadline-policy-{uuid4()}"
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT course_id FROM sgi_courses WHERE course_id = %(course_id)s FOR UPDATE""",
                    {"course_id": course_id},
                )
                if cursor.fetchone() is None:
                    raise InvalidAcademicCatalogError("Curso nao encontrado.")
                cursor.execute(
                    """UPDATE sgi_submission_deadline_policies
                       SET effective_to = %(effective_from)s
                       WHERE course_id = %(course_id)s AND effective_to IS NULL
                         AND effective_from < %(effective_from)s""",
                    {"course_id": course_id, "effective_from": effective_from},
                )
                cursor.execute(
                    """SELECT COALESCE(MAX(version_number), 0) + 1 AS next_version
                       FROM sgi_submission_deadline_policies WHERE course_id = %(course_id)s""",
                    {"course_id": course_id},
                )
                version_number = int(cursor.fetchone()["next_version"])
                cursor.execute(
                    """INSERT INTO sgi_submission_deadline_policies (
                           policy_id, course_id, months, version_number, effective_from,
                           configured_by, configured_at
                       ) VALUES (%(policy_id)s, %(course_id)s, %(months)s, %(version_number)s,
                           %(effective_from)s, %(configured_by)s, %(configured_at)s)
                       RETURNING *""",
                    {"policy_id": policy_id, "course_id": course_id, "months": months,
                     "version_number": version_number, "effective_from": effective_from,
                     "configured_by": configured_by, "configured_at": configured_at},
                )
                row = cursor.fetchone()
            self._audit_event_writer.append_event_in_transaction(
                replace(audit_event, entity_id=policy_id, course_id=course_id), connection
            )
            connection.commit()
        return self._deadline_policy(row)

    def transition_rule_version(
        self, *, course_id: str, grade_id: str, rule_version_id: str,
        expected_state_version: int, source_status: str, target_status: str,
        actor_user_id: str, note: str | None, audit_event: AuditEvent,
    ) -> AcademicRuleVersion | None:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """UPDATE sgi_academic_rule_versions
                       SET status = %(target_status)s, state_version = state_version + 1,
                           review_note = %(note)s,
                           approved_by = CASE
                               WHEN %(target_status)s = 'PENDING_ACTIVATION' THEN %(actor_user_id)s
                               WHEN %(target_status)s = 'CHANGES_REQUESTED' THEN NULL
                               ELSE approved_by
                           END,
                           approved_at = CASE
                               WHEN %(target_status)s = 'PENDING_ACTIVATION' THEN %(now)s
                               WHEN %(target_status)s = 'CHANGES_REQUESTED' THEN NULL
                               ELSE approved_at
                           END,
                           inactivated_by = CASE WHEN %(target_status)s = 'INACTIVE' THEN %(actor_user_id)s ELSE inactivated_by END,
                           inactivated_at = CASE WHEN %(target_status)s = 'INACTIVE' THEN %(now)s ELSE inactivated_at END
                       WHERE rule_version_id = %(rule_version_id)s
                         AND course_id = %(course_id)s AND grade_id = %(grade_id)s
                         AND status = %(source_status)s
                         AND state_version = %(expected_state_version)s
                       RETURNING *""",
                    {"target_status": target_status, "note": note,
                     "actor_user_id": actor_user_id, "now": now,
                     "rule_version_id": rule_version_id, "course_id": course_id,
                     "grade_id": grade_id, "source_status": source_status,
                     "expected_state_version": expected_state_version},
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    return None
            self._audit_event_writer.append_event_in_transaction(audit_event, connection)
            connection.commit()
        return self._rule_version(row)

    def deep_copy_rule_version(
        self, *, source_rule_version_id: str, destination_course_name: str,
        destination_course_code: str, actor_user_id: str,
        audit_event: AuditEvent,
    ) -> AcademicRuleVersion:
        course_id = f"course-{uuid4()}"
        grade_id = f"grade-{uuid4()}"
        rule_version_id = f"rule-version-{uuid4()}"
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT * FROM sgi_academic_rule_versions
                       WHERE rule_version_id = %(source)s AND status IN ('ACTIVE', 'SUPERSEDED')
                       FOR SHARE""", {"source": source_rule_version_id},
                )
                source = cursor.fetchone()
                if source is None:
                    raise InvalidAcademicCatalogError(
                        "A origem deve ser uma configuracao publicada elegivel."
                    )
                content = dict(source["canonical_content"])
                source_grade = dict(content["grade"])
                content["course"] = {"course_id": course_id, "code": destination_course_code,
                                     "name": destination_course_name}
                content["grade"] = {"grade_id": grade_id, "name": source_grade["name"]}
                category_map: dict[str, str] = {}
                subcategory_map: dict[str, str] = {}
                for category in content.get("categories", []):
                    old_category = str(category["category_id"])
                    category["category_id"] = f"category-{uuid4()}"
                    category_map[old_category] = str(category["category_id"])
                    for subcategory in category.get("subcategories", []):
                        old_subcategory = str(subcategory["subcategory_id"])
                        subcategory["subcategory_id"] = f"subcategory-{uuid4()}"
                        subcategory_map[old_subcategory] = str(subcategory["subcategory_id"])
                for rule in content.get("rules", []):
                    rule["rule_id"] = f"rule-{uuid4()}"
                    rule["category_id"] = category_map[str(rule["category_id"])]
                    if rule.get("subcategory_id") is not None:
                        rule["subcategory_id"] = subcategory_map[str(rule["subcategory_id"])]
                checksum = academic_rule_version_checksum(content)
                cursor.execute(
                    """INSERT INTO sgi_courses (course_id, name, code, active,
                           administrative_status, version, created_by, updated_by,
                           created_at, updated_at)
                       VALUES (%(course_id)s, %(name)s, %(code)s, FALSE, 'DRAFT', 1,
                           %(actor)s, %(actor)s, %(now)s, %(now)s)""",
                    {"course_id": course_id, "name": destination_course_name,
                     "code": destination_course_code, "actor": actor_user_id, "now": now},
                )
                cursor.execute(
                    """INSERT INTO sgi_curriculum_grades (grade_id, course_id, name,
                           active, admission_year_start, admission_year_end,
                           created_at, updated_at, administrative_status, version,
                           created_by, updated_by)
                       VALUES (%(grade_id)s, %(course_id)s, %(name)s, FALSE, NULL, NULL,
                           %(now)s, %(now)s, 'DRAFT', 1, %(actor)s, %(actor)s)""",
                    {"grade_id": grade_id, "course_id": course_id,
                     "name": source_grade["name"], "now": now, "actor": actor_user_id},
                )
                for requirement in content.get("requirements", []):
                    cursor.execute(
                        """INSERT INTO sgi_curricular_requirements (
                               requirement_id, grade_id, nature, required_hours,
                               mandatory, active, created_at, updated_at)
                           VALUES (%(id)s, %(grade)s, %(nature)s, %(hours)s,
                               %(mandatory)s, FALSE, %(now)s, %(now)s)""",
                        {"id": f"requirement-{uuid4()}", "grade": grade_id,
                         "nature": requirement["nature"],
                         "hours": requirement["required_hours"],
                         "mandatory": requirement["mandatory"], "now": now},
                    )
                for category in content.get("categories", []):
                    cursor.execute(
                        """INSERT INTO sgi_activity_categories (
                               course_id, category_id, name, nature, description,
                               active, requires_manual_review, created_at, updated_at,
                               grade_id, administrative_status, version, created_by, updated_by)
                           VALUES (%(course)s, %(id)s, %(name)s, 'AC', %(description)s,
                               FALSE, %(manual)s, %(now)s, %(now)s, %(grade)s,
                               'DRAFT', 1, %(actor)s, %(actor)s)""",
                        {"course": course_id, "id": category["category_id"],
                         "name": category["name"], "description": category.get("description"),
                         "manual": category["requires_manual_review"], "now": now,
                         "grade": grade_id, "actor": actor_user_id},
                    )
                    for subcategory in category.get("subcategories", []):
                        cursor.execute(
                            """INSERT INTO sgi_activity_subcategories (
                                   course_id, category_id, subcategory_id, name,
                                   description, active, created_at, updated_at, grade_id,
                                   administrative_status, version, created_by, updated_by)
                               VALUES (%(course)s, %(category)s, %(id)s, %(name)s,
                                   %(description)s, FALSE, %(now)s, %(now)s, %(grade)s,
                                   'DRAFT', 1, %(actor)s, %(actor)s)""",
                            {"course": course_id, "category": category["category_id"],
                             "id": subcategory["subcategory_id"], "name": subcategory["name"],
                             "description": subcategory.get("description"), "now": now,
                             "grade": grade_id, "actor": actor_user_id},
                        )
                for rule in content.get("rules", []):
                    cursor.execute(
                        """INSERT INTO sgi_curricular_rules (
                               rule_id, course_id, grade_id, nature, category_id, subtype,
                               admission_year_start, admission_year_end, limit_type,
                               limit_hours, limit_unit, requires_formal_proof,
                               allows_unlisted, active, created_at, updated_at,
                               effective_from, effective_to, requires_manual_review,
                               administrative_status, version, created_by, updated_by)
                           VALUES (%(id)s, %(course)s, %(grade)s, 'AC', %(category)s,
                               %(subcategory)s, %(year_start)s, %(year_end)s, %(limit_type)s,
                               %(limit_value)s, %(limit_unit)s, %(formal)s, %(unlisted)s,
                               FALSE, %(now)s, %(now)s, %(effective_from)s, %(effective_to)s,
                               %(manual)s, 'DRAFT', 1, %(actor)s, %(actor)s)""",
                        {"id": rule["rule_id"], "course": course_id, "grade": grade_id,
                         "category": rule["category_id"], "subcategory": rule.get("subcategory_id"),
                         "year_start": rule.get("admission_year_start"),
                         "year_end": rule.get("admission_year_end"),
                         "limit_type": rule["limit_type"], "limit_value": rule["limit_value"],
                         "limit_unit": rule["limit_unit"], "formal": rule["requires_formal_proof"],
                         "unlisted": rule["allows_unlisted"], "now": now,
                         "effective_from": rule.get("effective_from"),
                         "effective_to": rule.get("effective_to"),
                         "manual": rule["requires_manual_review"], "actor": actor_user_id},
                    )
                cursor.execute(
                    """INSERT INTO sgi_academic_rule_versions (
                           rule_version_id, course_id, grade_id, version_number, checksum,
                           canonical_content, effective_from, effective_to, status,
                           state_version, approved_by, approved_at, created_at,
                           copied_from_rule_version_id)
                       VALUES (%(id)s, %(course)s, %(grade)s, 1, %(checksum)s, %(content)s,
                            %(effective_from)s, %(effective_to)s, 'PENDING_REVIEW', 1,
                            NULL, NULL, %(now)s, %(source)s) RETURNING *""",
                    {"id": rule_version_id, "course": course_id, "grade": grade_id,
                     "checksum": checksum, "content": Jsonb(content),
                     "effective_from": source["effective_from"],
                     "effective_to": source["effective_to"], "actor": actor_user_id,
                     "now": now, "source": source_rule_version_id},
                )
                row = cursor.fetchone()
                cursor.execute(
                    """INSERT INTO sgi_course_configuration_copies (
                           copy_id, source_rule_version_id, destination_course_id,
                           destination_grade_id, destination_rule_version_id,
                           copied_by, copied_at)
                       VALUES (%(copy_id)s, %(source)s, %(course)s, %(grade)s,
                           %(version)s, %(actor)s, %(now)s)""",
                    {"copy_id": f"copy-{uuid4()}", "source": source_rule_version_id,
                     "course": course_id, "grade": grade_id, "version": rule_version_id,
                     "actor": actor_user_id, "now": now},
                )
            self._audit_event_writer.append_event_in_transaction(
                replace(audit_event, entity_id=rule_version_id, course_id=course_id), connection
            )
            connection.commit()
        return self._rule_version(row)

    def list_history(
        self, *, entity_type: str, entity_id: str, course_id: str | None = None
    ) -> list[AcademicCatalogHistoryEntry]:
        return self._query_many(
            """
            SELECT history_id, entity_type, entity_id, course_id, grade_id,
                   action, version, actor_user_id, occurred_at,
                   before_state, after_state
            FROM sgi_academic_catalog_history
            WHERE entity_type = %(entity_type)s AND entity_id = %(entity_id)s
              AND (%(course_id)s::text IS NULL OR course_id = %(course_id)s)
            ORDER BY occurred_at, history_id
            """,
            {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "course_id": course_id,
            },
            self._history,
        )

    def _mutate(
        self,
        *,
        query: str,
        values: dict[str, object],
        mapper: Callable[[dict[str, object]], T],
        entity_type: str,
        entity_id: str,
        course_id: str | None,
        grade_id: str | None,
        action: str,
        actor_user_id: str,
        audit_event: AuditEvent,
        before_query: str | None = None,
    ) -> T | None:
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                before_state: dict[str, object] | None = None
                with connection.cursor() as cursor:
                    if before_query is not None:
                        cursor.execute(before_query, values)
                        before_row = cursor.fetchone()
                        if before_row is not None:
                            before_state = before_row.get("state")  # type: ignore[assignment]
                    cursor.execute(query, values)
                    row = cursor.fetchone()
                    if row is None:
                        connection.rollback()
                        return None
                    occurred_at = datetime.now(UTC)
                    cursor.execute(
                        """
                        INSERT INTO sgi_academic_catalog_history (
                            history_id, entity_type, entity_id, course_id,
                            grade_id, action, version, actor_user_id,
                            occurred_at, before_state, after_state
                        ) VALUES (
                            %(history_id)s, %(entity_type)s, %(entity_id)s,
                            %(course_id)s, %(grade_id)s, %(action)s, %(version)s,
                            %(actor_user_id)s, %(occurred_at)s,
                            %(before_state)s, %(after_state)s
                        )
                        """,
                        {
                            "history_id": str(uuid4()),
                            "entity_type": entity_type,
                            "entity_id": entity_id,
                            "course_id": course_id,
                            "grade_id": grade_id,
                            "action": action,
                            "version": int(row["version"]),
                            "actor_user_id": actor_user_id,
                            "occurred_at": occurred_at,
                            "before_state": Jsonb(before_state) if before_state is not None else None,
                            "after_state": Jsonb(_json_state(row)),
                        },
                    )
                self._audit_event_writer.append_event_in_transaction(
                    replace(
                        audit_event,
                        entity_id=audit_event.entity_id or entity_id,
                        course_id=audit_event.course_id or course_id,
                    ),
                    connection,
                )
                connection.commit()
            return mapper(row)
        except errors.UniqueViolation as exc:
            if entity_type in {
                "ACTIVITY",
                "ACTIVITY_VERSION",
                "ACTIVITY_ITEM",
                "ACTIVITY_RULE",
                "GLOBAL_RULE",
            }:
                raise AcademicActivityCatalogUniquenessError(
                    "Já existe um registro com estes identificadores no catálogo pedagógico."
                ) from exc
            raise AcademicCatalogConflictError(
                "Já existe um registro acadêmico com estes identificadores."
            ) from exc
        except (errors.ForeignKeyViolation, errors.CheckViolation) as exc:
            raise InvalidAcademicCatalogError(
                "As referências ou valores do catálogo acadêmico são inválidos."
            ) from exc

    def _query_one(
        self,
        query: str,
        values: dict[str, object],
        mapper: Callable[[dict[str, object]], T],
    ) -> T | None:
        rows = self._raw_many(query, values)
        return mapper(rows[0]) if rows else None

    def _query_many(
        self,
        query: str,
        values: dict[str, object],
        mapper: Callable[[dict[str, object]], T],
    ) -> list[T]:
        return [mapper(row) for row in self._raw_many(query, values)]

    def _raw_many(
        self, query: str, values: dict[str, object]
    ) -> list[dict[str, object]]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, values)
                return list(cursor.fetchall())

    @staticmethod
    def _course(row: dict[str, object]) -> Course:
        return Course(
            course_id=str(row["course_id"]),
            name=str(row["name"]),
            code=str(row["code"]),
            active=bool(row["active"]),
            administrative_status=AcademicCatalogState(str(row["administrative_status"])),
            version=int(row["version"]),
            created_by=str(row["created_by"]) if row.get("created_by") else None,
            updated_by=str(row["updated_by"]) if row.get("updated_by") else None,
            created_at=row.get("created_at"),  # type: ignore[arg-type]
            updated_at=row.get("updated_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _activity(row: dict[str, object]) -> AcademicActivity:
        return AcademicActivity(
            activity_id=str(row["activity_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            name=str(row["name"]),
            description=str(row["description"]) if row.get("description") is not None else None,
            required_hours=int(row["required_hours"]),
            state=AcademicCatalogState(str(row["state"])),
            created_by=str(row["created_by"]),
            created_at=row["created_at"],  # type: ignore[arg-type]
            version=int(row.get("version") or 1),
            approved_by=str(row["approved_by"]) if row.get("approved_by") else None,
            approved_at=row.get("approved_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _activity_taxonomy(row: dict[str, object]) -> AcademicActivityTaxonomy:
        return AcademicActivityTaxonomy(
            taxonomy_id=str(row["taxonomy_id"]),
            course_id=str(row["course_id"]),
            parent_taxonomy_id=(
                str(row["parent_taxonomy_id"])
                if row.get("parent_taxonomy_id") is not None
                else None
            ),
            name=str(row["name"]),
            active=bool(row["active"]),
        )

    @staticmethod
    def _activity_version(row: dict[str, object]) -> AcademicActivityVersion:
        return AcademicActivityVersion(
            activity_version_id=str(row["activity_version_id"]),
            activity_id=str(row["activity_id"]),
            version_number=int(row["version_number"]),
            status=AcademicActivityVersionStatus(str(row["status"])),
            checksum=str(row["checksum"]),
            canonical_content=row["canonical_content"],  # type: ignore[arg-type]
            effective_from=row["effective_from"],  # type: ignore[arg-type]
            effective_to=row.get("effective_to"),  # type: ignore[arg-type]
            authored_by=str(row["authored_by"]),
            authored_at=row["authored_at"],  # type: ignore[arg-type]
            state_version=int(row.get("state_version") or 1),
        )

    @staticmethod
    def _activity_rule(row: dict[str, object]) -> AcademicActivityRule:
        return AcademicActivityRule(
            activity_rule_id=str(row["activity_rule_id"]),
            item_id=str(row["item_id"]),
            rule_kind=str(row["rule_kind"]),
            rule_content=row["rule_content"],  # type: ignore[arg-type]
        )

    @staticmethod
    def _global_rule(row: dict[str, object]) -> AcademicActivityGlobalRule:
        return AcademicActivityGlobalRule(
            global_rule_id=str(row["global_rule_id"]),
            activity_version_id=str(row["activity_version_id"]),
            rule_kind=str(row["rule_kind"]),
            rule_content=row["rule_content"],  # type: ignore[arg-type]
        )

    @staticmethod
    def _requirement(row: dict[str, object]) -> CurricularRequirement:
        return CurricularRequirement(
            requirement_id=str(row["requirement_id"]),
            grade_id=str(row["grade_id"]),
            nature=CurricularRequirementNature(str(row["nature"])),
            required_hours=int(row["required_hours"]),
            mandatory=bool(row["mandatory"]),
            active=bool(row["active"]),
        )

    @staticmethod
    def _rule_version(row: dict[str, object]) -> AcademicRuleVersion:
        return AcademicRuleVersion(
            rule_version_id=str(row["rule_version_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            version_number=int(row["version_number"]),
            checksum=str(row["checksum"]),
            canonical_content=row["canonical_content"],  # type: ignore[arg-type]
            effective_from=row["effective_from"],  # type: ignore[arg-type]
            effective_to=row.get("effective_to"),  # type: ignore[arg-type]
            status=AcademicRuleVersionStatus(str(row["status"])),
            approved_by=(str(row["approved_by"]) if row.get("approved_by") else None),
            approved_at=row.get("approved_at"),  # type: ignore[arg-type]
            state_version=int(row["state_version"]),
            activated_by=(str(row["activated_by"]) if row.get("activated_by") else None),
            activated_at=row.get("activated_at"),  # type: ignore[arg-type]
            superseded_at=row.get("superseded_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _deadline_policy(row: dict[str, object]) -> SubmissionDeadlinePolicy:
        return SubmissionDeadlinePolicy(
            policy_id=str(row["policy_id"]),
            course_id=str(row["course_id"]),
            months=int(row["months"]),
            version_number=int(row["version_number"]),
            effective_from=row["effective_from"],  # type: ignore[arg-type]
            configured_by=str(row["configured_by"]),
            configured_at=row["configured_at"],  # type: ignore[arg-type]
        )

    @staticmethod
    def _grade(row: dict[str, object]) -> CurriculumGrade:
        return CurriculumGrade(
            grade_id=str(row["grade_id"]),
            course_id=str(row["course_id"]),
            name=str(row["name"]),
            active=bool(row["active"]),
            admission_year_start=int(row["admission_year_start"]) if row.get("admission_year_start") is not None else None,
            admission_year_end=int(row["admission_year_end"]) if row.get("admission_year_end") is not None else None,
            administrative_status=AcademicCatalogState(str(row["administrative_status"])),
            version=int(row["version"]),
            created_by=str(row["created_by"]) if row.get("created_by") else None,
            updated_by=str(row["updated_by"]) if row.get("updated_by") else None,
            created_at=row.get("created_at"),  # type: ignore[arg-type]
            updated_at=row.get("updated_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _category(
        row: dict[str, object], subcategories: tuple[ActivitySubcategory, ...]
    ) -> ActivityCategory:
        return ActivityCategory(
            category_id=str(row["category_id"]),
            course_id=str(row["course_id"]),
            name=str(row["name"]),
            nature=CurricularRequirementNature(str(row["nature"])),
            description=str(row["description"]) if row.get("description") is not None else None,
            active=bool(row["active"]),
            requires_manual_review=bool(row["requires_manual_review"]),
            subcategories=subcategories,
            grade_id=str(row["grade_id"]) if row.get("grade_id") is not None else None,
            administrative_status=AcademicCatalogState(str(row["administrative_status"])),
            version=int(row["version"]),
            created_by=str(row["created_by"]) if row.get("created_by") else None,
            updated_by=str(row["updated_by"]) if row.get("updated_by") else None,
            created_at=row.get("created_at"),  # type: ignore[arg-type]
            updated_at=row.get("updated_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _subcategory(row: dict[str, object]) -> ActivitySubcategory:
        return ActivitySubcategory(
            subcategory_id=str(row["subcategory_id"]),
            course_id=str(row["course_id"]),
            category_id=str(row["category_id"]),
            name=str(row["name"]),
            description=str(row["description"]) if row.get("description") is not None else None,
            active=bool(row["active"]),
            grade_id=str(row["grade_id"]) if row.get("grade_id") is not None else None,
            administrative_status=AcademicCatalogState(str(row["administrative_status"])),
            version=int(row["version"]),
            created_by=str(row["created_by"]) if row.get("created_by") else None,
            updated_by=str(row["updated_by"]) if row.get("updated_by") else None,
            created_at=row.get("created_at"),  # type: ignore[arg-type]
            updated_at=row.get("updated_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _rule(row: dict[str, object]) -> CurricularRule:
        return CurricularRule(
            rule_id=str(row["rule_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            nature=CurricularRequirementNature(str(row["nature"])),
            category_id=str(row["category_id"]),
            subtype=str(row["subtype"]) if row.get("subtype") is not None else None,
            admission_year_start=int(row["admission_year_start"]) if row.get("admission_year_start") is not None else None,
            admission_year_end=int(row["admission_year_end"]) if row.get("admission_year_end") is not None else None,
            limit_type=CurricularRuleLimitType(str(row["limit_type"])),
            limit_hours=int(row["limit_hours"]),
            limit_unit=CurricularRuleLimitUnit(str(row["limit_unit"])),
            requires_formal_proof=bool(row["requires_formal_proof"]),
            allows_unlisted=bool(row["allows_unlisted"]),
            active=bool(row["active"]),
            effective_from=row.get("effective_from"),  # type: ignore[arg-type]
            effective_to=row.get("effective_to"),  # type: ignore[arg-type]
            requires_manual_review=bool(row["requires_manual_review"]),
            administrative_status=AcademicCatalogState(str(row["administrative_status"])),
            version=int(row["version"]),
            created_by=str(row["created_by"]) if row.get("created_by") else None,
            updated_by=str(row["updated_by"]) if row.get("updated_by") else None,
            created_at=row.get("created_at"),  # type: ignore[arg-type]
            updated_at=row.get("updated_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _assignment(row: dict[str, object]) -> ValidatorCourseAssignment:
        return ValidatorCourseAssignment(
            assignment_id=str(row["assignment_id"]),
            user_id=str(row["user_id"]),
            course_id=str(row["course_id"]),
            can_parameterize_rules=bool(row["can_parameterize_rules"]),
            active=bool(row["active"]),
            created_at=row["created_at"],  # type: ignore[arg-type]
            updated_at=row["updated_at"],  # type: ignore[arg-type]
            valid_from=row.get("valid_from"),  # type: ignore[arg-type]
            valid_to=row.get("valid_to"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _succession(row: dict[str, object]) -> CurriculumGradeSuccession:
        return CurriculumGradeSuccession(
            succession_id=str(row["succession_id"]),
            course_id=str(row["course_id"]),
            source_grade_id=str(row["source_grade_id"]),
            source_grade_name=str(row["source_grade_name"]),
            target_grade_id=str(row["target_grade_id"]),
            target_grade_name=str(row["target_grade_name"]),
            effective_from=row["effective_from"],  # type: ignore[arg-type]
            effective_to=row.get("effective_to"),  # type: ignore[arg-type]
            source_reference=str(row["source_reference"]),
            active=bool(row["active"]),
            created_at=row["created_at"],  # type: ignore[arg-type]
            state=GradeSuccessionState(str(row.get("state", "LEGACY_UNCLASSIFIED"))),
            state_version=int(row.get("state_version", 1)),
            submitted_at=row.get("submitted_at"),  # type: ignore[arg-type]
            approved_by=str(row["approved_by"]) if row.get("approved_by") else None,
            approved_at=row.get("approved_at"),  # type: ignore[arg-type]
            inactivated_by=(
                str(row["inactivated_by"]) if row.get("inactivated_by") else None
            ),
            inactivated_at=row.get("inactivated_at"),  # type: ignore[arg-type]
            removed_by=str(row["removed_by"]) if row.get("removed_by") else None,
            removed_at=row.get("removed_at"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _succession_event(row: dict[str, object]) -> CurriculumGradeSuccessionEvent:
        return CurriculumGradeSuccessionEvent(
            event_id=str(row["event_id"]),
            succession_id=str(row["succession_id"]),
            course_id=str(row["course_id"]),
            source_grade_id=str(row["source_grade_id"]),
            target_grade_id=str(row["target_grade_id"]),
            event_type=str(row["event_type"]),
            previous_state=(
                GradeSuccessionState(str(row["previous_state"]))
                if row.get("previous_state")
                else None
            ),
            new_state=GradeSuccessionState(str(row["new_state"])),
            snapshot=dict(row["snapshot"]),  # type: ignore[arg-type]
            actor_user_id=str(row["actor_user_id"]),
            state_version=int(row["state_version"]),
            occurred_at=row["occurred_at"],  # type: ignore[arg-type]
        )

    @staticmethod
    def _history(row: dict[str, object]) -> AcademicCatalogHistoryEntry:
        return AcademicCatalogHistoryEntry(
            history_id=str(row["history_id"]),
            entity_type=str(row["entity_type"]),
            entity_id=str(row["entity_id"]),
            course_id=str(row["course_id"]) if row.get("course_id") else None,
            grade_id=str(row["grade_id"]) if row.get("grade_id") else None,
            action=str(row["action"]),
            version=int(row["version"]),
            actor_user_id=str(row["actor_user_id"]),
            occurred_at=row["occurred_at"],  # type: ignore[arg-type]
            before_state=row.get("before_state"),  # type: ignore[arg-type]
            after_state=row.get("after_state"),  # type: ignore[arg-type]
        )

    @staticmethod
    def _rule_select(suffix: str) -> str:
        return """
            SELECT rule_id, course_id, grade_id, nature, category_id, subtype,
                   admission_year_start, admission_year_end, limit_type,
                   limit_hours, limit_unit, requires_formal_proof,
                   allows_unlisted, active, effective_from, effective_to,
                   requires_manual_review, administrative_status, version,
                   created_by, updated_by, created_at, updated_at
            FROM sgi_curricular_rules
        """ + suffix

    @staticmethod
    def _rule_values(
        command: RuleCommand,
        *,
        course_id: str,
        grade_id: str,
        rule_id: str,
        actor_user_id: str,
        now: datetime,
    ) -> dict[str, object]:
        return {
            "rule_id": rule_id,
            "course_id": course_id,
            "grade_id": grade_id,
            "category_id": command.category_id,
            "subcategory_id": command.subcategory_id,
            "admission_year_start": command.admission_year_start,
            "admission_year_end": command.admission_year_end,
            "limit_type": command.limit_type.value,
            "limit_value": command.limit_value,
            "limit_unit": command.limit_unit.value,
            "requires_formal_proof": command.requires_formal_proof,
            "allows_unlisted": command.allows_unlisted,
            "effective_from": command.effective_from,
            "effective_to": command.effective_to,
            "requires_manual_review": command.requires_manual_review,
            "actor_user_id": actor_user_id,
            "now": now,
        }


def _json_state(row: dict[str, object]) -> dict[str, object]:
    state: dict[str, object] = {}
    for key, value in row.items():
        if isinstance(value, datetime):
            state[key] = value.astimezone(UTC).isoformat()
        elif isinstance(value, (str, int, float, bool)) or value is None:
            state[key] = value
        else:
            state[key] = str(value)
    return state
