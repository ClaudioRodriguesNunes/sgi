from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from uuid import uuid4

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.academic import (
    AcademicCatalogState,
    AcademicProfile,
    AcademicRuleVersion,
    AcademicRuleVersionStatus,
    AcademicStatus,
    ActivityCategory,
    ActivitySubcategory,
    Course,
    CurricularRequirement,
    CurricularRequirementNature,
    CurricularRule,
    CurricularRuleLimitType,
    CurricularRuleLimitUnit,
    CurriculumGrade,
    DuplicateEnrollmentError,
    SubmissionDeadlinePolicy,
    ValidatorCourseAssignment,
)
from backend.app.domain.certificates import (
    AcademicTimelineAxis,
    AcademicTimelineEntry,
    CertificateAlreadySubmittedError,
    CertificateDocenteStatus,
    CertificateCollectionLimitError,
    CertificateEvidenceFile,
    CertificateFileAlreadyAttachedError,
    CertificateFileReference,
    CertificateIdempotencyConflictError,
    CertificateInstitutionalStatus,
    ProjectCondition,
    ScholarshipCondition,
    CertificateMetadataDraft,
    CertificateDraftLifecycle,
    CertificateVersionConflictError,
    CertificateMetadataStatus,
    CertificateSubmissionError,
    SubmittedCertificate,
    CertificateRevision,
    SubmittedCertificateSummary,
    ValidatorCertificateDetail,
    ValidatorCertificateDecisionHistoryEntry,
    ValidatorCertificateInstitutionalForwarding,
    ValidatorInstitutionalStatusUpdate,
    ValidatorQueueCertificateSummary,
    ValidatorQueueFilters,
    InvalidInstitutionalForwardingError,
)
from backend.app.domain.audit import AuditEvent
from backend.app.domain.operations import NotificationOutboxItem, Task
from backend.app.infrastructure.audit_repositories import TransactionalAuditEventWriter
from backend.app.infrastructure.operations_repositories import (
    TransactionalOperationalEventWriter,
)


class PostgresAcademicRepository:
    def __init__(
        self,
        dsn: str,
        *,
        audit_event_writer: TransactionalAuditEventWriter | None = None,
        operational_event_writer: TransactionalOperationalEventWriter | None = None,
    ) -> None:
        self._dsn = dsn
        self._audit_event_writer = audit_event_writer
        self._operational_event_writer = operational_event_writer

    def _append_audit_event(
        self,
        audit_event: AuditEvent,
        connection: psycopg.Connection[dict[str, object]],
    ) -> None:
        if not isinstance(audit_event, AuditEvent):
            raise RuntimeError("Audit event is required for this mutation.")
        if self._audit_event_writer is None:
            raise RuntimeError("Transactional audit writer is not configured.")
        self._audit_event_writer.append_event_in_transaction(audit_event, connection)

    def _append_operational_messages(
        self,
        messages: tuple[tuple[NotificationOutboxItem, Task], ...],
        connection: psycopg.Connection[dict[str, object]],
    ) -> None:
        if not messages:
            return
        if self._operational_event_writer is None:
            raise RuntimeError("Transactional operational writer is not configured.")
        for outbox_item, task in messages:
            self._operational_event_writer.append_outbox_and_task_in_transaction(
                outbox_item,
                task,
                connection,
            )

    def get_academic_profile_by_user_id(
        self,
        user_id: str,
    ) -> AcademicProfile | None:
        query = """
        SELECT
            profile_id,
            user_id,
            course_id,
            grade_id,
            enrollment,
            current_period,
            academic_status,
            admission_year,
            created_at,
            updated_at
        FROM sgi_academic_profiles
        WHERE user_id = %(user_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"user_id": user_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._academic_profile_from_record(row)

    def get_academic_binding_status_by_user_id(self, user_id: str) -> str | None:
        """Read-only bridge used by legacy submission/profile consumers."""
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT status FROM sgi_academic_bindings WHERE student_user_id=%s",
                (user_id,),
            ).fetchone()
        return None if row is None else str(row["status"])

    def save_academic_profile(self, profile: AcademicProfile) -> AcademicProfile:
        query = """
        INSERT INTO sgi_academic_profiles (
            profile_id,
            user_id,
            course_id,
            grade_id,
            enrollment,
            current_period,
            academic_status,
            admission_year,
            created_at,
            updated_at
        ) VALUES (
            %(profile_id)s,
            %(user_id)s,
            %(course_id)s,
            %(grade_id)s,
            %(enrollment)s,
            %(current_period)s,
            %(academic_status)s,
            %(admission_year)s,
            %(created_at)s,
            %(updated_at)s
        )
        ON CONFLICT (user_id) DO UPDATE SET
            course_id = EXCLUDED.course_id,
            grade_id = EXCLUDED.grade_id,
            enrollment = EXCLUDED.enrollment,
            current_period = EXCLUDED.current_period,
            academic_status = EXCLUDED.academic_status,
            admission_year = EXCLUDED.admission_year,
            updated_at = EXCLUDED.updated_at
        RETURNING
            profile_id,
            user_id,
            course_id,
            grade_id,
            enrollment,
            current_period,
            academic_status,
            admission_year,
            created_at,
            updated_at
        """

        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        query,
                        {
                            "profile_id": profile.profile_id,
                            "user_id": profile.user_id,
                            "course_id": profile.course_id,
                            "grade_id": profile.grade_id,
                            "enrollment": profile.enrollment,
                            "current_period": profile.current_period,
                            "academic_status": profile.academic_status.value,
                            "admission_year": profile.admission_year,
                            "created_at": profile.created_at,
                            "updated_at": profile.updated_at,
                        },
                    )
                    row = cursor.fetchone()
                connection.commit()
        except errors.UniqueViolation as exc:
            raise DuplicateEnrollmentError("Enrollment is already registered.") from exc

        if row is None:
            raise RuntimeError("Failed to persist the SGI academic profile.")
        return self._academic_profile_from_record(row)

    def get_course(self, course_id: str) -> Course | None:
        query = """
        SELECT course_id, name, code, active, administrative_status
        FROM sgi_courses
        WHERE course_id = %(course_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"course_id": course_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._course_from_record(row)

    def get_curriculum_grade(self, grade_id: str) -> CurriculumGrade | None:
        query = """
        SELECT grade_id, course_id, name, active,
               admission_year_start, admission_year_end
        FROM sgi_curriculum_grades
        WHERE grade_id = %(grade_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"grade_id": grade_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._curriculum_grade_from_record(row)

    def list_active_courses_with_grades(
        self,
    ) -> list[tuple[Course, list[CurriculumGrade]]]:
        query = """
        SELECT
            course.course_id,
            course.name AS course_name,
            course.code,
            course.active AS course_active,
            grade.grade_id,
            grade.name AS grade_name,
            grade.active AS grade_active
            , grade.admission_year_start AS grade_admission_year_start
            , grade.admission_year_end AS grade_admission_year_end
        FROM sgi_courses AS course
        INNER JOIN sgi_curriculum_grades AS grade
            ON grade.course_id = course.course_id
        WHERE course.active = TRUE
          AND grade.active = TRUE
        ORDER BY course.name, grade.name
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query)
                rows = cursor.fetchall()

        grouped: dict[str, tuple[Course, list[CurriculumGrade]]] = {}
        for row in rows:
            course = Course(
                course_id=str(row["course_id"]),
                name=str(row["course_name"]),
                code=str(row["code"]),
                active=bool(row["course_active"]),
            )
            grade = CurriculumGrade(
                grade_id=str(row["grade_id"]),
                course_id=str(row["course_id"]),
                name=str(row["grade_name"]),
                active=bool(row["grade_active"]),
                admission_year_start=(
                    int(row["grade_admission_year_start"])
                    if row["grade_admission_year_start"] is not None else None
                ),
                admission_year_end=(
                    int(row["grade_admission_year_end"])
                    if row["grade_admission_year_end"] is not None else None
                ),
            )
            if course.course_id not in grouped:
                grouped[course.course_id] = (course, [])
            grouped[course.course_id][1].append(grade)
        return list(grouped.values())

    def save_validator_course_assignment(
        self,
        assignment: ValidatorCourseAssignment,
        *,
        requested_can_parameterize_rules: bool | None,
        audit_event_factory: Callable[[str], AuditEvent],
    ) -> ValidatorCourseAssignment:
        if not callable(audit_event_factory):
            raise RuntimeError("Audit event factory is required for scope mutations.")

        select_query = """
        SELECT
            assignment_id,
            user_id,
            course_id,
            can_parameterize_rules,
            active,
            created_at,
            updated_at,
            valid_from,
            valid_to
        FROM sgi_validator_courses
        WHERE user_id = %(user_id)s
          AND course_id = %(course_id)s
        FOR UPDATE
        """

        insert_query = """
        INSERT INTO sgi_validator_courses (
            assignment_id,
            user_id,
            course_id,
            can_parameterize_rules,
            active,
            created_at,
            updated_at,
            valid_from,
            valid_to
        ) VALUES (
            %(assignment_id)s,
            %(user_id)s,
            %(course_id)s,
            %(can_parameterize_rules)s,
            %(active)s,
            %(created_at)s,
            %(updated_at)s,
            %(valid_from)s,
            %(valid_to)s
        )
        ON CONFLICT (user_id, course_id) DO NOTHING
        RETURNING
            assignment_id,
            user_id,
            course_id,
            can_parameterize_rules,
            active,
            created_at,
            updated_at,
            valid_from,
            valid_to
        """

        update_query = """
        UPDATE sgi_validator_courses
        SET
            can_parameterize_rules = %(can_parameterize_rules)s,
            active = TRUE,
            updated_at = %(updated_at)s,
            valid_from = %(valid_from)s,
            valid_to = %(valid_to)s
        WHERE user_id = %(user_id)s
          AND course_id = %(course_id)s
        RETURNING
            assignment_id,
            user_id,
            course_id,
            can_parameterize_rules,
            active,
            created_at,
            updated_at,
            valid_from,
            valid_to
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    select_query,
                    {
                        "user_id": assignment.user_id,
                        "course_id": assignment.course_id,
                    },
                )
                current_row = cursor.fetchone()
                operation: str | None = None

                if current_row is None:
                    desired_delegation = bool(requested_can_parameterize_rules)
                    cursor.execute(
                        insert_query,
                        {
                            "assignment_id": assignment.assignment_id,
                            "user_id": assignment.user_id,
                            "course_id": assignment.course_id,
                            "can_parameterize_rules": desired_delegation,
                            "active": assignment.active,
                            "created_at": assignment.created_at,
                            "updated_at": assignment.updated_at,
                            "valid_from": assignment.valid_from or assignment.created_at,
                            "valid_to": assignment.valid_to,
                        },
                    )
                    row = cursor.fetchone()
                    if row is not None:
                        operation = (
                            "ASSIGNED_WITH_DELEGATION"
                            if desired_delegation
                            else "ASSIGNED"
                        )
                    else:
                        # A concurrent insertion won the unique-key race. Re-read and
                        # decide against the now-persisted state in this transaction.
                        cursor.execute(
                            select_query,
                            {
                                "user_id": assignment.user_id,
                                "course_id": assignment.course_id,
                                "valid_from": assignment.valid_from or assignment.created_at,
                                "valid_to": assignment.valid_to,
                            },
                        )
                        current_row = cursor.fetchone()
                        if current_row is None:
                            raise RuntimeError(
                                "Failed to lock the SGI validator-course assignment."
                            )

                if current_row is not None:
                    current_active = bool(current_row["active"])
                    current_delegation = bool(
                        current_row["can_parameterize_rules"]
                    )
                    desired_delegation = (
                        current_delegation
                        if requested_can_parameterize_rules is None and current_active
                        else bool(requested_can_parameterize_rules)
                    )

                    if current_active and current_delegation == desired_delegation:
                        row = current_row
                    else:
                        if not current_active:
                            operation = (
                                "ACTIVATED_WITH_DELEGATION"
                                if desired_delegation
                                else "ACTIVATED"
                            )
                        elif desired_delegation:
                            operation = "DELEGATION_GRANTED"
                        else:
                            operation = "DELEGATION_REVOKED"

                        cursor.execute(
                            update_query,
                            {
                                "user_id": assignment.user_id,
                                "course_id": assignment.course_id,
                                "can_parameterize_rules": desired_delegation,
                                "updated_at": assignment.updated_at,
                                "valid_from": assignment.valid_from or assignment.created_at,
                                "valid_to": assignment.valid_to,
                            },
                        )
                        row = cursor.fetchone()

                if row is None:
                    raise RuntimeError(
                        "Failed to persist the SGI validator-course assignment."
                    )
                if operation is not None:
                    self._append_audit_event(
                        audit_event_factory(operation),
                        connection,
                    )
            connection.commit()

        return self._validator_course_assignment_from_record(row)

    def get_validator_course_assignment(
        self,
        *,
        user_id: str,
        course_id: str,
    ) -> ValidatorCourseAssignment | None:
        query = """
        SELECT
            assignment_id,
            user_id,
            course_id,
            can_parameterize_rules,
            active,
            created_at,
            updated_at,
            valid_from,
            valid_to
        FROM sgi_validator_courses
        WHERE user_id = %(user_id)s
          AND course_id = %(course_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "user_id": user_id,
                        "course_id": course_id,
                    },
                )
                row = cursor.fetchone()

        if row is None:
            return None
        return self._validator_course_assignment_from_record(row)

    def deactivate_validator_course_assignment(
        self,
        *,
        user_id: str,
        course_id: str,
        updated_at: datetime,
        audit_event_factory: Callable[[str], AuditEvent],
    ) -> ValidatorCourseAssignment | None:
        if not callable(audit_event_factory):
            raise RuntimeError("Audit event factory is required for scope mutations.")

        select_query = """
        SELECT
            assignment_id,
            user_id,
            course_id,
            can_parameterize_rules,
            active,
            created_at,
            updated_at,
            valid_from,
            valid_to
        FROM sgi_validator_courses
        WHERE user_id = %(user_id)s
          AND course_id = %(course_id)s
        FOR UPDATE
        """

        update_query = """
        UPDATE sgi_validator_courses
        SET
            active = FALSE,
            updated_at = %(updated_at)s
        WHERE user_id = %(user_id)s
          AND course_id = %(course_id)s
        RETURNING
            assignment_id,
            user_id,
            course_id,
            can_parameterize_rules,
            active,
            created_at,
            updated_at,
            valid_from,
            valid_to
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    select_query,
                    {
                        "user_id": user_id,
                        "course_id": course_id,
                    },
                )
                row = cursor.fetchone()
                if row is not None and bool(row["active"]):
                    cursor.execute(
                        update_query,
                        {
                            "user_id": user_id,
                            "course_id": course_id,
                            "updated_at": updated_at,
                        },
                    )
                    row = cursor.fetchone()
                    if row is None:
                        raise RuntimeError(
                            "Failed to deactivate the SGI validator-course assignment."
                        )
                    self._append_audit_event(
                        audit_event_factory("DEACTIVATED"),
                        connection,
                    )
            connection.commit()

        if row is None:
            return None
        return self._validator_course_assignment_from_record(row)

    def list_active_courses_for_validator(self, user_id: str) -> list[Course]:
        query = """
        SELECT
            course.course_id,
            course.name,
            course.code,
            course.active
        FROM sgi_validator_courses AS assignment
        INNER JOIN sgi_courses AS course
            ON course.course_id = assignment.course_id
        WHERE assignment.user_id = %(user_id)s
          AND assignment.active = TRUE
          AND assignment.valid_from <= NOW()
          AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
          AND course.active = TRUE
        ORDER BY course.name, course.course_id
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"user_id": user_id})
                rows = cursor.fetchall()

        return [self._course_from_record(row) for row in rows]

    def list_active_course_ids_for_validator(self, user_id: str) -> list[str]:
        query = """
        SELECT assignment.course_id
        FROM sgi_validator_courses AS assignment
        INNER JOIN sgi_courses AS course
            ON course.course_id = assignment.course_id
        WHERE assignment.user_id = %(user_id)s
          AND assignment.active = TRUE
          AND assignment.valid_from <= NOW()
          AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
          AND course.active = TRUE
        ORDER BY assignment.course_id
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"user_id": user_id})
                rows = cursor.fetchall()

        return [str(row["course_id"]) for row in rows]

    def list_active_validators_for_course(
        self,
        course_id: str,
    ) -> list[ValidatorCourseAssignment]:
        query = """
        SELECT
            assignment.assignment_id,
            assignment.user_id,
            assignment.course_id,
            assignment.can_parameterize_rules,
            assignment.active,
            assignment.created_at,
            assignment.updated_at
        FROM sgi_validator_courses AS assignment
        INNER JOIN sgi_courses AS course
            ON course.course_id = assignment.course_id
           AND course.active = TRUE
        INNER JOIN sgi_user_capability_grants AS capability
            ON capability.user_id = assignment.user_id
           AND capability.capability = 'VALIDATE_CERTIFICATES'
           AND capability.active = TRUE
        WHERE assignment.course_id = %(course_id)s
          AND assignment.active = TRUE
          AND assignment.valid_from <= NOW()
          AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
        ORDER BY assignment.user_id
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"course_id": course_id})
                rows = cursor.fetchall()

        return [self._validator_course_assignment_from_record(row) for row in rows]

    def list_active_curricular_requirements(
        self,
        grade_id: str,
    ) -> list[CurricularRequirement]:
        query = """
        SELECT
            requirement_id,
            grade_id,
            nature,
            required_hours,
            mandatory,
            active
        FROM sgi_curricular_requirements
        WHERE grade_id = %(grade_id)s
          AND active = TRUE
        ORDER BY nature
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"grade_id": grade_id})
                rows = cursor.fetchall()

        return [self._curricular_requirement_from_record(row) for row in rows]

    def list_active_activity_categories(
        self,
        course_id: str,
    ) -> list[ActivityCategory]:
        category_query = """
        SELECT
            category_id,
            course_id,
            name,
            nature,
            description,
            active,
            requires_manual_review
        FROM sgi_activity_categories
        WHERE course_id = %(course_id)s
          AND active = TRUE
        ORDER BY nature, name, category_id
        """
        subcategory_query = """
        SELECT
            subcategory.subcategory_id,
            subcategory.course_id,
            subcategory.category_id,
            subcategory.name,
            subcategory.description,
            subcategory.active
        FROM sgi_activity_subcategories AS subcategory
        INNER JOIN sgi_activity_categories AS category
            ON category.course_id = subcategory.course_id
           AND category.category_id = subcategory.category_id
        WHERE subcategory.course_id = %(course_id)s
          AND subcategory.active = TRUE
          AND category.active = TRUE
        ORDER BY
            subcategory.category_id,
            subcategory.name,
            subcategory.subcategory_id
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(category_query, {"course_id": course_id})
                category_rows = cursor.fetchall()
                cursor.execute(subcategory_query, {"course_id": course_id})
                subcategory_rows = cursor.fetchall()

        subcategories_by_category: dict[str, list[ActivitySubcategory]] = {}
        for row in subcategory_rows:
            subcategory = self._activity_subcategory_from_record(row)
            subcategories_by_category.setdefault(
                subcategory.category_id,
                [],
            ).append(subcategory)

        return [
            self._activity_category_from_record(
                row,
                subcategories=tuple(
                    subcategories_by_category.get(str(row["category_id"]), [])
                ),
            )
            for row in category_rows
        ]

    def list_active_curricular_rules(
        self,
        grade_id: str,
        admission_year: int,
    ) -> list[CurricularRule]:
        query = """
        SELECT
            rule.rule_id,
            rule.course_id,
            rule.grade_id,
            rule.nature,
            rule.category_id,
            rule.subtype,
            rule.admission_year_start,
            rule.admission_year_end,
            rule.limit_type,
            rule.limit_hours,
            rule.limit_unit,
            rule.requires_formal_proof,
            rule.allows_unlisted,
            rule.active
        FROM sgi_curricular_rules AS rule
        INNER JOIN sgi_activity_categories AS category
            ON category.course_id = rule.course_id
           AND category.category_id = rule.category_id
           AND category.nature = rule.nature
        LEFT JOIN sgi_activity_subcategories AS subcategory
            ON subcategory.course_id = rule.course_id
           AND subcategory.category_id = rule.category_id
           AND subcategory.subcategory_id = rule.subtype
        WHERE rule.grade_id = %(grade_id)s
          AND rule.active = TRUE
          AND category.active = TRUE
          AND (rule.subtype IS NULL OR subcategory.active = TRUE)
          AND (
                rule.admission_year_start IS NULL
                OR rule.admission_year_start <= %(admission_year)s
          )
          AND (
                rule.admission_year_end IS NULL
                OR rule.admission_year_end >= %(admission_year)s
          )
        ORDER BY
            rule.nature,
            rule.category_id,
            rule.subtype NULLS FIRST,
            rule.limit_type
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "grade_id": grade_id,
                        "admission_year": admission_year,
                    },
                )
                rows = cursor.fetchall()

        return [self._curricular_rule_from_record(row) for row in rows]

    def list_active_academic_rule_versions(
        self, course_id: str, grade_id: str, applied_at: datetime
    ) -> list[AcademicRuleVersion]:
        query = """
        SELECT rule_version_id, course_id, grade_id, version_number, checksum,
               canonical_content, effective_from, effective_to, status,
               state_version, approved_by, approved_at, activated_by,
               activated_at, superseded_at
        FROM sgi_academic_rule_versions
        WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
          AND status = 'ACTIVE'
          AND effective_from <= %(applied_at)s
          AND (effective_to IS NULL OR %(applied_at)s < effective_to)
        ORDER BY version_number DESC
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "course_id": course_id,
                        "grade_id": grade_id,
                        "applied_at": applied_at,
                    },
                )
                rows = cursor.fetchall()
        return [self._academic_rule_version_from_record(row) for row in rows]

    def get_submission_deadline_policy(
        self, course_id: str, applied_at: datetime
    ) -> SubmissionDeadlinePolicy | None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """SELECT * FROM sgi_submission_deadline_policies
                   WHERE course_id = %(course_id)s
                     AND effective_from <= %(applied_at)s
                     AND (effective_to IS NULL OR %(applied_at)s < effective_to)
                   ORDER BY version_number DESC LIMIT 1""",
                {"course_id": course_id, "applied_at": applied_at},
            ).fetchone()
        if row is None:
            return None
        return SubmissionDeadlinePolicy(
            policy_id=str(row["policy_id"]), course_id=str(row["course_id"]),
            months=int(row["months"]), version_number=int(row["version_number"]),
            effective_from=row["effective_from"],  # type: ignore[arg-type]
            configured_by=str(row["configured_by"]),
            configured_at=row["configured_at"],  # type: ignore[arg-type]
        )

    def save_certificate_metadata_draft(
        self,
        draft: CertificateMetadataDraft,
        *,
        audit_event: AuditEvent,
    ) -> CertificateMetadataDraft:
        query = """
        INSERT INTO sgi_certificate_metadata_drafts (
            metadata_id,
            user_id,
            profile_id,
            course_id,
            grade_id,
            category_id,
            category_nature,
            subtype,
            activity_title,
            declared_hours,
            realization_month,
            realization_year,
            reference_semester,
            responsible_institution,
            proof_type,
            unit_count,
            potential_hours,
            potential_rule,
            status,
            version,
            lifecycle_status,
            withdrawn_at,
            project_condition,
            project_name,
            scholarship_condition,
            created_at,
            updated_at
        ) VALUES (
            %(metadata_id)s,
            %(user_id)s,
            %(profile_id)s,
            %(course_id)s,
            %(grade_id)s,
            %(category_id)s,
            %(category_nature)s,
            %(subtype)s,
            %(activity_title)s,
            %(declared_hours)s,
            %(realization_month)s,
            %(realization_year)s,
            %(reference_semester)s,
            %(responsible_institution)s,
            %(proof_type)s,
            %(unit_count)s,
            %(potential_hours)s,
            %(potential_rule)s,
            %(status)s,
            %(version)s,
            %(lifecycle_status)s,
            %(withdrawn_at)s,
            %(project_condition)s,
            %(project_name)s,
            %(scholarship_condition)s,
            %(created_at)s,
            %(updated_at)s
        )
        RETURNING
            metadata_id,
            user_id,
            profile_id,
            course_id,
            grade_id,
            category_id,
            category_nature,
            subtype,
            activity_title,
            declared_hours,
            realization_month,
            realization_year,
            reference_semester,
            responsible_institution,
            proof_type,
            unit_count,
            potential_hours,
            potential_rule,
            status,
            version,
            lifecycle_status,
            withdrawn_at,
            project_condition,
            project_name,
            scholarship_condition,
            created_at,
            updated_at
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "metadata_id": draft.metadata_id,
                        "user_id": draft.user_id,
                        "profile_id": draft.profile_id,
                        "course_id": draft.course_id,
                        "grade_id": draft.grade_id,
                        "category_id": draft.category_id,
                        "category_nature": draft.category_nature.value,
                        "subtype": draft.subtype,
                        "activity_title": draft.activity_title,
                        "declared_hours": draft.declared_hours,
                        "realization_month": draft.realization_month,
                        "realization_year": draft.realization_year,
                        "reference_semester": draft.reference_semester,
                        "responsible_institution": draft.responsible_institution,
                        "proof_type": draft.proof_type,
                        "unit_count": draft.unit_count,
                        "potential_hours": draft.potential_hours,
                        "potential_rule": draft.potential_rule,
                        "status": draft.status.value,
                        "version": draft.version,
                        "lifecycle_status": draft.lifecycle_status.value if draft.lifecycle_status else None,
                        "withdrawn_at": draft.withdrawn_at,
                        "project_condition": draft.project_condition.value if draft.project_condition else None,
                        "project_name": draft.project_name,
                        "scholarship_condition": draft.scholarship_condition.value if draft.scholarship_condition else None,
                        "created_at": draft.created_at,
                        "updated_at": draft.updated_at,
                    },
                )
                row = cursor.fetchone()
            if row is not None:
                self._append_audit_event(audit_event, connection)
            connection.commit()

        if row is None:
            raise RuntimeError("Failed to persist the SGI certificate metadata draft.")
        return self._certificate_metadata_draft_from_record(row)

    def get_certificate_metadata_draft(
        self,
        metadata_id: str,
    ) -> CertificateMetadataDraft | None:
        query = """
        SELECT
            metadata_id,
            user_id,
            profile_id,
            course_id,
            grade_id,
            category_id,
            category_nature,
            subtype,
            activity_title,
            declared_hours,
            realization_month,
            realization_year,
            reference_semester,
            responsible_institution,
            proof_type,
            unit_count,
            potential_hours,
            potential_rule,
            status,
            version,
            lifecycle_status,
            withdrawn_at,
            project_condition,
            project_name,
            scholarship_condition,
            created_at,
            updated_at
        FROM sgi_certificate_metadata_drafts
        WHERE metadata_id = %(metadata_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"metadata_id": metadata_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._certificate_metadata_draft_from_record(row)

    def get_certificate_metadata_draft_for_student(
        self,
        metadata_id: str,
        user_id: str,
    ) -> CertificateMetadataDraft | None:
        query = """
        SELECT
            draft.metadata_id,
            draft.user_id,
            draft.profile_id,
            draft.course_id,
            draft.grade_id,
            draft.category_id,
            draft.category_nature,
            draft.subtype,
            draft.activity_title,
            draft.declared_hours,
            draft.realization_month,
            draft.realization_year,
            draft.reference_semester,
            draft.responsible_institution,
            draft.proof_type,
            draft.unit_count,
            draft.potential_hours,
            draft.potential_rule,
            draft.status,
            draft.version,
            draft.lifecycle_status,
            draft.withdrawn_at,
            draft.project_condition,
            draft.project_name,
            draft.scholarship_condition,
            draft.created_at,
            draft.updated_at
        FROM sgi_certificate_metadata_drafts AS draft
        INNER JOIN sgi_academic_profiles AS profile
            ON profile.profile_id = draft.profile_id
            AND profile.user_id = draft.user_id
            AND profile.course_id = draft.course_id
            AND profile.grade_id = draft.grade_id
        WHERE draft.metadata_id = %(metadata_id)s
          AND draft.user_id = %(user_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {"metadata_id": metadata_id, "user_id": user_id},
                )
                row = cursor.fetchone()

        if row is None:
            return None
        return self._certificate_metadata_draft_from_record(row)

    def get_resumable_certificate_metadata_draft_for_student(
        self,
        user_id: str,
    ) -> CertificateMetadataDraft | None:
        query = """
        SELECT
            draft.metadata_id, draft.user_id, draft.profile_id, draft.course_id,
            draft.grade_id, draft.category_id, draft.category_nature, draft.subtype,
            draft.activity_title, draft.declared_hours, draft.realization_month,
            draft.realization_year, draft.reference_semester,
            draft.responsible_institution, draft.proof_type, draft.unit_count,
            draft.potential_hours, draft.potential_rule, draft.status, draft.version,
            draft.lifecycle_status, draft.withdrawn_at, draft.created_at,
            draft.updated_at, draft.project_condition, draft.project_name,
            draft.scholarship_condition
        FROM sgi_certificate_metadata_drafts AS draft
        INNER JOIN sgi_academic_profiles AS profile
            ON profile.profile_id = draft.profile_id
            AND profile.user_id = draft.user_id
            AND profile.course_id = draft.course_id
            AND profile.grade_id = draft.grade_id
        LEFT JOIN sgi_submitted_certificates AS submitted
            ON submitted.metadata_id = draft.metadata_id
            AND submitted.user_id = draft.user_id
        WHERE draft.user_id = %(user_id)s
          AND draft.version IS NOT NULL
          AND draft.withdrawn_at IS NULL
          AND draft.lifecycle_status IN ('DRAFT', 'CORRECTION')
          AND (
              submitted.certificate_id IS NULL
              OR submitted.docente_status = 'DEVOLVIDO_PARA_CORRECAO'
          )
        ORDER BY draft.updated_at DESC, draft.metadata_id DESC
        LIMIT 1
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"user_id": user_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._certificate_metadata_draft_from_record(row)

    def get_certificate_file_reference_by_metadata_id(
        self,
        metadata_id: str,
    ) -> CertificateFileReference | None:
        query = """
        SELECT
            file_id,
            metadata_id,
            user_id,
            original_filename,
            storage_reference,
            content_hash_algorithm,
            content_hash,
            extension,
            size_bytes,
            mime_type,
            uploaded_at
        FROM sgi_certificate_file_references
        WHERE metadata_id = %(metadata_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"metadata_id": metadata_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._certificate_file_reference_from_record(row)

    def update_certificate_metadata_draft_for_student(self, draft: CertificateMetadataDraft, *, expected_version: int, audit_event: AuditEvent) -> CertificateMetadataDraft | None:
        query = """
        UPDATE sgi_certificate_metadata_drafts SET
          subtype=%(subtype)s, activity_title=%(activity_title)s,
          declared_hours=%(declared_hours)s, realization_month=%(realization_month)s,
          realization_year=%(realization_year)s, reference_semester=%(reference_semester)s,
          responsible_institution=%(responsible_institution)s, proof_type=%(proof_type)s,
          unit_count=%(unit_count)s, project_condition=%(project_condition)s,
          project_name=%(project_name)s, scholarship_condition=%(scholarship_condition)s,
          updated_at=%(updated_at)s, version=version+1
        WHERE metadata_id=%(metadata_id)s AND user_id=%(user_id)s
          AND version=%(expected_version)s AND lifecycle_status IN ('DRAFT','CORRECTION')
        RETURNING *
        """
        values = {
            "metadata_id": draft.metadata_id, "user_id": draft.user_id,
            "expected_version": expected_version, "subtype": draft.subtype,
            "activity_title": draft.activity_title, "declared_hours": draft.declared_hours,
            "realization_month": draft.realization_month, "realization_year": draft.realization_year,
            "reference_semester": draft.reference_semester,
            "responsible_institution": draft.responsible_institution, "proof_type": draft.proof_type,
            "unit_count": draft.unit_count, "updated_at": draft.updated_at,
            "project_condition": draft.project_condition.value if draft.project_condition else None,
            "project_name": draft.project_name,
            "scholarship_condition": draft.scholarship_condition.value if draft.scholarship_condition else None,
        }
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, values)
                row = cursor.fetchone()
            if row is not None:
                self._append_audit_event(audit_event, connection)
            connection.commit()
        return self._certificate_metadata_draft_from_record(row) if row else None

    def withdraw_certificate_for_student(self, metadata_id: str, user_id: str, *, expected_version: int, withdrawn_at: datetime, audit_event: AuditEvent) -> CertificateMetadataDraft | None:
        query = """
        WITH eligible AS (
          SELECT d.metadata_id FROM sgi_certificate_metadata_drafts d
          JOIN sgi_submitted_certificates s ON s.metadata_id=d.metadata_id AND s.user_id=d.user_id
          WHERE d.metadata_id=%(metadata_id)s AND d.user_id=%(user_id)s
            AND d.version=%(expected_version)s AND d.lifecycle_status IN ('SUBMITTED','CORRECTION')
            AND s.docente_status IN ('SUBMETIDO','EM_ANALISE','DEVOLVIDO_PARA_CORRECAO')
            AND s.withdrawn_at IS NULL
        ), marked AS (
          UPDATE sgi_submitted_certificates s SET withdrawn_at=%(withdrawn_at)s
          FROM eligible e WHERE s.metadata_id=e.metadata_id RETURNING s.metadata_id
        )
        UPDATE sgi_certificate_metadata_drafts d
        SET lifecycle_status='WITHDRAWN', withdrawn_at=%(withdrawn_at)s,
            updated_at=%(withdrawn_at)s, version=version+1
        FROM marked m WHERE d.metadata_id=m.metadata_id RETURNING d.*
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"metadata_id": metadata_id, "user_id": user_id, "expected_version": expected_version, "withdrawn_at": withdrawn_at})
                row = cursor.fetchone()
            if row is not None:
                self._append_audit_event(audit_event, connection)
            connection.commit()
        return self._certificate_metadata_draft_from_record(row) if row else None

    def get_certificate_file_reference_by_metadata_id_for_student(
        self,
        metadata_id: str,
        user_id: str,
    ) -> CertificateFileReference | None:
        references = self.list_certificate_file_references_for_student(
            metadata_id, user_id
        )
        return references[0] if references else None

    def list_certificate_file_references_for_student(
        self,
        metadata_id: str,
        user_id: str,
    ) -> list[CertificateFileReference]:
        query = """
        SELECT
            file_reference.file_id,
            file_reference.metadata_id,
            file_reference.user_id,
            file_reference.original_filename,
            file_reference.storage_reference,
            file_reference.content_hash_algorithm,
            file_reference.content_hash,
            file_reference.extension,
            file_reference.size_bytes,
            file_reference.mime_type,
            file_reference.uploaded_at,
            file_reference.draft_position,
            file_reference.detached_at,
            file_reference.idempotency_key,
            file_reference.request_fingerprint,
            draft.version AS draft_version
        FROM sgi_certificate_file_references AS file_reference
        INNER JOIN sgi_certificate_metadata_drafts AS draft
            ON draft.metadata_id = file_reference.metadata_id
            AND draft.user_id = file_reference.user_id
        INNER JOIN sgi_academic_profiles AS profile
            ON profile.profile_id = draft.profile_id
            AND profile.user_id = draft.user_id
            AND profile.course_id = draft.course_id
            AND profile.grade_id = draft.grade_id
        WHERE file_reference.metadata_id = %(metadata_id)s
          AND file_reference.user_id = %(user_id)s
          AND file_reference.detached_at IS NULL
        ORDER BY file_reference.draft_position, file_reference.file_id
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {"metadata_id": metadata_id, "user_id": user_id},
                )
                rows = cursor.fetchall()

        return [self._certificate_file_reference_from_record(row) for row in rows]

    def get_certificate_file_reference_by_idempotency_key_for_student(
        self, metadata_id: str, user_id: str, idempotency_key: str
    ) -> CertificateFileReference | None:
        query = """
        SELECT file_reference.*, draft.version AS draft_version
        FROM sgi_certificate_file_references AS file_reference
        JOIN sgi_certificate_metadata_drafts AS draft
          ON draft.metadata_id = file_reference.metadata_id
         AND draft.user_id = file_reference.user_id
        WHERE file_reference.metadata_id = %(metadata_id)s
          AND file_reference.user_id = %(user_id)s
          AND file_reference.idempotency_key = %(idempotency_key)s
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                query,
                {
                    "metadata_id": metadata_id,
                    "user_id": user_id,
                    "idempotency_key": idempotency_key,
                },
            ).fetchone()
        return self._certificate_file_reference_from_record(row) if row else None

    def save_certificate_file_reference(
        self,
        file_reference: CertificateFileReference,
        *,
        expected_version: int,
        audit_event: AuditEvent,
    ) -> CertificateFileReference:
        insert_query = """
        INSERT INTO sgi_certificate_file_references (
            file_id,
            metadata_id,
            user_id,
            original_filename,
            stored_filename,
            storage_path,
            storage_reference,
            content_hash_algorithm,
            content_hash,
            extension,
            size_bytes,
            mime_type,
            uploaded_at,
            draft_position,
            idempotency_key,
            request_fingerprint
        ) VALUES (
            %(file_id)s,
            %(metadata_id)s,
            %(user_id)s,
            %(original_filename)s,
            %(stored_filename)s,
            %(storage_path)s,
            %(storage_reference)s,
            %(content_hash_algorithm)s,
            %(content_hash)s,
            %(extension)s,
            %(size_bytes)s,
            %(mime_type)s,
            %(uploaded_at)s,
            %(draft_position)s,
            %(idempotency_key)s,
            %(request_fingerprint)s
        )
        RETURNING
            file_id,
            metadata_id,
            user_id,
            original_filename,
            storage_reference,
            content_hash_algorithm,
            content_hash,
            extension,
            size_bytes,
            mime_type,
            uploaded_at,
            draft_position,
            detached_at,
            idempotency_key,
            request_fingerprint
        """
        values = {
            "file_id": file_reference.file_id,
            "metadata_id": file_reference.metadata_id,
            "user_id": file_reference.user_id,
            "original_filename": file_reference.original_filename,
            "stored_filename": f"{file_reference.file_id}.{file_reference.extension}",
            "storage_path": None,
            "storage_reference": file_reference.storage_reference,
            "content_hash_algorithm": file_reference.content_hash_algorithm,
            "content_hash": file_reference.content_hash,
            "extension": file_reference.extension,
            "size_bytes": file_reference.size_bytes,
            "mime_type": file_reference.mime_type,
            "uploaded_at": file_reference.uploaded_at,
            "idempotency_key": file_reference.idempotency_key,
            "request_fingerprint": file_reference.request_fingerprint,
            "expected_version": expected_version,
        }
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT version, lifecycle_status
                    FROM sgi_certificate_metadata_drafts
                    WHERE metadata_id = %(metadata_id)s AND user_id = %(user_id)s
                    FOR UPDATE
                    """,
                    values,
                )
                draft = cursor.fetchone()
                if draft is None:
                    raise CertificateVersionConflictError("O rascunho não está disponível.")
                cursor.execute(
                    """
                    SELECT *, %(draft_version)s::integer AS draft_version
                    FROM sgi_certificate_file_references
                    WHERE metadata_id = %(metadata_id)s AND user_id = %(user_id)s
                      AND idempotency_key = %(idempotency_key)s
                    """,
                    {**values, "draft_version": int(draft["version"])},
                )
                replay = cursor.fetchone()
                if replay is not None:
                    if (
                        replay["request_fingerprint"] != file_reference.request_fingerprint
                        or replay["detached_at"] is not None
                    ):
                        raise CertificateIdempotencyConflictError(
                            "A chave de idempotência já foi usada por outra intenção de upload."
                        )
                    connection.rollback()
                    return replace(
                        self._certificate_file_reference_from_record(replay),
                        idempotent_replay=True,
                    )
                if int(draft["version"]) != expected_version:
                    raise CertificateVersionConflictError("A versão do rascunho foi alterada.")
                if str(draft["lifecycle_status"]) not in {"DRAFT", "CORRECTION"}:
                    raise CertificateVersionConflictError("O estado atual não permite alterar anexos.")
                cursor.execute(
                    """
                    SELECT COUNT(*) AS active_count
                    FROM sgi_certificate_file_references
                    WHERE metadata_id = %(metadata_id)s AND user_id = %(user_id)s
                      AND detached_at IS NULL
                    """,
                    values,
                )
                active_count = int(cursor.fetchone()["active_count"])
                if active_count >= 5:
                    raise CertificateCollectionLimitError(
                        "A coleção aceita no máximo cinco arquivos."
                    )
                values["draft_position"] = active_count + 1
                cursor.execute(insert_query, values)
                row = cursor.fetchone()
                cursor.execute(
                    """
                    UPDATE sgi_certificate_metadata_drafts
                    SET version = version + 1, updated_at = %(uploaded_at)s
                    WHERE metadata_id = %(metadata_id)s AND user_id = %(user_id)s
                    RETURNING version
                    """,
                    values,
                )
                new_version = int(cursor.fetchone()["version"])
                self._append_audit_event(audit_event, connection)
            connection.commit()
        return replace(
            self._certificate_file_reference_from_record(row),
            draft_version=new_version,
        )

    def detach_certificate_file_reference_for_student(
        self, metadata_id: str, file_id: str, user_id: str, *,
        expected_version: int, detached_at: datetime, audit_event: AuditEvent,
    ) -> int | None:
        values = {
            "metadata_id": metadata_id, "file_id": file_id, "user_id": user_id,
            "expected_version": expected_version, "detached_at": detached_at,
        }
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT version, lifecycle_status FROM sgi_certificate_metadata_drafts
                    WHERE metadata_id=%(metadata_id)s AND user_id=%(user_id)s FOR UPDATE""",
                    values,
                )
                draft = cursor.fetchone()
                if draft is None:
                    return None
                cursor.execute(
                    """SELECT draft_position, detached_at FROM sgi_certificate_file_references
                    WHERE metadata_id=%(metadata_id)s AND file_id=%(file_id)s
                      AND user_id=%(user_id)s""",
                    values,
                )
                item = cursor.fetchone()
                if item is None:
                    return None
                if item["detached_at"] is not None:
                    connection.rollback()
                    return int(draft["version"])
                if int(draft["version"]) != expected_version:
                    raise CertificateVersionConflictError("A versão do rascunho foi alterada.")
                if str(draft["lifecycle_status"]) not in {"DRAFT", "CORRECTION"}:
                    raise CertificateVersionConflictError("O estado atual não permite alterar anexos.")
                removed_position = int(item["draft_position"])
                cursor.execute(
                    """UPDATE sgi_certificate_file_references
                    SET detached_at=%(detached_at)s, draft_position=NULL
                    WHERE file_id=%(file_id)s""", values,
                )
                cursor.execute(
                    """UPDATE sgi_certificate_file_references
                    SET draft_position = draft_position + 100
                    WHERE metadata_id=%(metadata_id)s AND user_id=%(user_id)s
                      AND detached_at IS NULL AND draft_position > %(removed_position)s""",
                    {**values, "removed_position": removed_position},
                )
                cursor.execute(
                    """UPDATE sgi_certificate_file_references
                    SET draft_position = draft_position - 101
                    WHERE metadata_id=%(metadata_id)s AND user_id=%(user_id)s
                      AND detached_at IS NULL AND draft_position > 100""", values,
                )
                cursor.execute(
                    """UPDATE sgi_certificate_metadata_drafts
                    SET version=version+1, updated_at=%(detached_at)s
                    WHERE metadata_id=%(metadata_id)s AND user_id=%(user_id)s
                    RETURNING version""", values,
                )
                new_version = int(cursor.fetchone()["version"])
                self._append_audit_event(audit_event, connection)
            connection.commit()
        return new_version

    def backfill_certificate_file_integrity(
        self,
        file_id: str,
        *,
        storage_reference: str,
        content_hash_algorithm: str,
        content_hash: str,
    ) -> bool:
        query = """
        UPDATE sgi_certificate_file_references
        SET content_hash_algorithm = %(content_hash_algorithm)s,
            content_hash = %(content_hash)s
        WHERE file_id = %(file_id)s
          AND storage_reference = %(storage_reference)s
          AND content_hash_algorithm IS NULL
          AND content_hash IS NULL
        RETURNING file_id
        """
        values = {
            "file_id": file_id,
            "storage_reference": storage_reference,
            "content_hash_algorithm": content_hash_algorithm,
            "content_hash": content_hash,
        }
        with psycopg.connect(self._dsn) as connection:
            updated = connection.execute(query, values).fetchone()
            if updated is not None:
                connection.commit()
                return True
            existing = connection.execute(
                """
                SELECT 1
                FROM sgi_certificate_file_references
                WHERE file_id = %(file_id)s
                  AND storage_reference = %(storage_reference)s
                  AND content_hash_algorithm = %(content_hash_algorithm)s
                  AND content_hash = %(content_hash)s
                """,
                values,
            ).fetchone()
            return existing is not None

    def get_legacy_certificate_storage_path(self, file_id: str) -> str | None:
        """Resolve a legacy path only inside infrastructure for the local adapter."""
        query = r"""
        SELECT storage_path
        FROM sgi_certificate_file_references
        WHERE file_id = %(file_id)s
          AND storage_reference LIKE 'legacy_v0\_%%' ESCAPE '\\'
          AND storage_path IS NOT NULL
        """
        with psycopg.connect(self._dsn) as connection:
            row = connection.execute(query, {"file_id": file_id}).fetchone()
        return None if row is None else str(row[0])

    def get_submitted_certificate_by_metadata_id(
        self,
        metadata_id: str,
    ) -> SubmittedCertificate | None:
        query = """
        SELECT
            submitted.certificate_id,
            submitted.metadata_id,
            submitted.file_id,
            submitted.user_id,
            submitted.profile_id,
            submitted.course_id,
            submitted.grade_id,
            COALESCE(submitted.snapshot_category_id, metadata.category_id) AS category_id,
            COALESCE(submitted.snapshot_category_nature, metadata.category_nature) AS category_nature,
            COALESCE(submitted.snapshot_subtype, metadata.subtype) AS subtype,
            submitted.docente_status,
            submitted.institutional_status,
            submitted.homologated_hours,
            submitted.submitted_at,
            submitted.withdrawn_at,
            submitted.final_category_id,
            submitted.final_subtype,
            submitted.academic_rule_version_id,
            submitted.academic_rule_checksum,
            submitted.academic_calculation_snapshot
            , submitted.current_revision_id AS revision_id
            , submitted.current_revision_number AS revision_number
            , submitted.snapshot_project_condition AS project_condition
            , submitted.snapshot_project_name AS project_name
            , submitted.snapshot_scholarship_condition AS scholarship_condition
        FROM sgi_submitted_certificates AS submitted
        INNER JOIN sgi_certificate_metadata_drafts AS metadata
            ON metadata.metadata_id = submitted.metadata_id
        WHERE submitted.metadata_id = %(metadata_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"metadata_id": metadata_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._submitted_certificate_from_record(row)

    def get_submitted_certificate_by_metadata_id_for_student(
        self,
        metadata_id: str,
        user_id: str,
    ) -> SubmittedCertificate | None:
        query = """
        SELECT
            submitted.certificate_id,
            submitted.metadata_id,
            submitted.file_id,
            submitted.user_id,
            submitted.profile_id,
            submitted.course_id,
            submitted.grade_id,
            COALESCE(submitted.snapshot_category_id, metadata.category_id) AS category_id,
            COALESCE(submitted.snapshot_category_nature, metadata.category_nature) AS category_nature,
            COALESCE(submitted.snapshot_subtype, metadata.subtype) AS subtype,
            submitted.docente_status,
            submitted.institutional_status,
            submitted.homologated_hours,
            submitted.submitted_at,
            submitted.final_category_id,
            submitted.final_subtype,
            submitted.academic_rule_version_id,
            submitted.academic_rule_checksum,
            submitted.academic_calculation_snapshot
            , submitted.current_revision_id AS revision_id
            , submitted.current_revision_number AS revision_number
            , submitted.snapshot_project_condition AS project_condition
            , submitted.snapshot_project_name AS project_name
            , submitted.snapshot_scholarship_condition AS scholarship_condition
        FROM sgi_submitted_certificates AS submitted
        INNER JOIN sgi_certificate_metadata_drafts AS metadata
            ON metadata.metadata_id = submitted.metadata_id
            AND metadata.user_id = submitted.user_id
            AND metadata.profile_id = submitted.profile_id
            AND metadata.course_id = submitted.course_id
            AND metadata.grade_id = submitted.grade_id
        INNER JOIN sgi_academic_profiles AS profile
            ON profile.profile_id = submitted.profile_id
            AND profile.user_id = submitted.user_id
            AND profile.course_id = submitted.course_id
            AND profile.grade_id = submitted.grade_id
        WHERE submitted.metadata_id = %(metadata_id)s
          AND submitted.user_id = %(user_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {"metadata_id": metadata_id, "user_id": user_id},
                )
                row = cursor.fetchone()

        if row is None:
            return None
        return self._submitted_certificate_from_record(row)

    def save_submitted_certificate(
        self,
        certificate: SubmittedCertificate,
        *,
        file_references: tuple[CertificateFileReference, ...],
        expected_version: int,
        audit_event: AuditEvent,
        operational_messages: tuple[tuple[NotificationOutboxItem, Task], ...] = (),
    ) -> SubmittedCertificate:
        if certificate.revision_id is None:
            raise CertificateSubmissionError("A revisão confirmada precisa de identificador.")
        if not 1 <= len(file_references) <= 5:
            raise CertificateSubmissionError("A revisão exige de um a cinco arquivos.")
        if any(
            reference.draft_position != position
            for position, reference in enumerate(file_references, start=1)
        ):
            raise CertificateSubmissionError("A ordem da coleção de evidências é inválida.")
        params = {
            "certificate_id": certificate.certificate_id,
            "revision_id": certificate.revision_id,
            "revision_number": certificate.revision_number,
            "metadata_id": certificate.metadata_id,
            "file_id": certificate.file_id,
            "user_id": certificate.user_id,
            "profile_id": certificate.profile_id,
            "course_id": certificate.course_id,
            "grade_id": certificate.grade_id,
            "docente_status": certificate.docente_status.value,
            "institutional_status": certificate.institutional_status.value,
            "homologated_hours": certificate.homologated_hours,
            "submitted_at": certificate.submitted_at,
            "academic_rule_version_id": certificate.academic_rule_version_id,
            "academic_rule_checksum": certificate.academic_rule_checksum,
            "academic_calculation_snapshot": Jsonb(certificate.academic_calculation_snapshot),
            "document_date": certificate.document_date,
            "deadline_policy_id": certificate.deadline_policy_id,
            "deadline_policy_version": certificate.deadline_policy_version,
            "deadline_months": certificate.deadline_months,
            "deadline_date": certificate.deadline_date,
            "submitted_outside_deadline": certificate.submitted_outside_deadline,
            "late_submission_justification": certificate.late_submission_justification,
            "expected_version": expected_version,
        }
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT certificate_id, docente_status, current_revision_number
                    FROM sgi_submitted_certificates
                    WHERE metadata_id = %(metadata_id)s AND user_id = %(user_id)s
                    FOR UPDATE
                    """,
                    params,
                )
                existing = cursor.fetchone()
                if existing is None:
                    if certificate.revision_number != 1:
                        raise CertificateVersionConflictError("A sequência da revisão foi alterada.")
                elif (
                    str(existing["certificate_id"]) != certificate.certificate_id
                    or str(existing["docente_status"])
                    != CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO.value
                    or int(existing["current_revision_number"]) + 1
                    != certificate.revision_number
                ):
                    raise CertificateAlreadySubmittedError(
                        "O estado atual do certificado não permite reenvio."
                    )

                cursor.execute(
                    """
                    UPDATE sgi_certificate_metadata_drafts
                    SET lifecycle_status = 'SUBMITTED', version = version + 1,
                        updated_at = %(submitted_at)s
                    WHERE metadata_id = %(metadata_id)s AND user_id = %(user_id)s
                      AND version = %(expected_version)s
                      AND lifecycle_status IN ('DRAFT', 'CORRECTION')
                    RETURNING version
                    """,
                    params,
                )
                version_row = cursor.fetchone()
                if version_row is None:
                    raise CertificateVersionConflictError("A versão ou o estado do rascunho foi alterado.")
                cursor.execute(
                    """
                    INSERT INTO sgi_certificate_revisions (
                        revision_id, certificate_id, revision_number, metadata_id,
                        file_id, author_user_id, user_id, profile_id, course_id,
                        grade_id, activity_title, category_id, category_nature,
                        subtype, declared_hours, realization_month, realization_year,
                        reference_semester, responsible_institution, proof_type,
                        project_condition, project_name, scholarship_condition,
                        unit_count, potential_hours, potential_rule,
                        original_filename, storage_reference, content_hash_algorithm,
                        content_hash, file_extension, file_size_bytes, file_mime_type,
                        file_uploaded_at, academic_rule_version_id,
                        academic_rule_checksum, academic_calculation_snapshot,
                        document_date, deadline_policy_id, deadline_policy_version,
                        deadline_months, deadline_date, submitted_outside_deadline,
                        late_submission_justification, submitted_at
                    )
                    SELECT
                        %(revision_id)s, %(certificate_id)s, %(revision_number)s,
                        d.metadata_id, f.file_id, %(user_id)s, d.user_id,
                        d.profile_id, d.course_id, d.grade_id, d.activity_title,
                        d.category_id, d.category_nature, d.subtype,
                        d.declared_hours, d.realization_month, d.realization_year,
                        d.reference_semester, d.responsible_institution, d.proof_type,
                        d.project_condition, d.project_name, d.scholarship_condition,
                        d.unit_count, d.potential_hours, COALESCE(d.potential_rule, ''),
                        f.original_filename, f.storage_reference,
                        f.content_hash_algorithm, f.content_hash, f.extension,
                        f.size_bytes, f.mime_type, f.uploaded_at,
                        rv.rule_version_id, rv.checksum,
                        %(academic_calculation_snapshot)s, %(document_date)s,
                        %(deadline_policy_id)s, %(deadline_policy_version)s,
                        %(deadline_months)s, %(deadline_date)s,
                        %(submitted_outside_deadline)s,
                        %(late_submission_justification)s, %(submitted_at)s
                    FROM sgi_certificate_metadata_drafts AS d
                    JOIN sgi_certificate_file_references AS f
                      ON f.file_id = %(file_id)s AND f.metadata_id = d.metadata_id
                     AND f.user_id = d.user_id
                    JOIN sgi_academic_rule_versions AS rv
                      ON rv.rule_version_id = %(academic_rule_version_id)s
                     AND rv.course_id = d.course_id AND rv.grade_id = d.grade_id
                     AND rv.checksum = %(academic_rule_checksum)s
                     AND rv.status = 'ACTIVE'
                     AND rv.effective_from <= %(submitted_at)s
                     AND (rv.effective_to IS NULL OR %(submitted_at)s < rv.effective_to)
                    WHERE d.metadata_id = %(metadata_id)s AND d.user_id = %(user_id)s
                      AND d.project_condition IN ('COM_PROJETO', 'SEM_PROJETO')
                      AND d.scholarship_condition IN ('COM_BOLSA', 'SEM_BOLSA')
                    RETURNING revision_id
                    """,
                    params,
                )
                if cursor.fetchone() is None:
                    raise CertificateSubmissionError(
                        "O snapshot completo da revisão não pôde ser confirmado."
                    )
                cursor.executemany(
                    """
                    INSERT INTO sgi_certificate_revision_files (
                        revision_id, file_id, position, original_filename,
                        storage_reference, content_hash_algorithm, content_hash,
                        file_extension, file_size_bytes, file_mime_type,
                        file_uploaded_at
                    ) VALUES (
                        %(revision_id)s, %(file_id)s, %(position)s,
                        %(original_filename)s, %(storage_reference)s,
                        %(content_hash_algorithm)s, %(content_hash)s,
                        %(file_extension)s, %(file_size_bytes)s,
                        %(file_mime_type)s, %(file_uploaded_at)s
                    )
                    """,
                    [
                        {
                            "revision_id": certificate.revision_id,
                            "file_id": reference.file_id,
                            "position": reference.draft_position,
                            "original_filename": reference.original_filename,
                            "storage_reference": reference.storage_reference,
                            "content_hash_algorithm": reference.content_hash_algorithm,
                            "content_hash": reference.content_hash,
                            "file_extension": reference.extension,
                            "file_size_bytes": reference.size_bytes,
                            "file_mime_type": reference.mime_type,
                            "file_uploaded_at": reference.uploaded_at,
                        }
                        for reference in file_references
                    ],
                )

                if existing is None:
                    cursor.execute(
                        """
                        INSERT INTO sgi_submitted_certificates (
                            certificate_id, metadata_id, file_id, user_id, profile_id,
                            course_id, grade_id, docente_status, institutional_status,
                            homologated_hours, submitted_at, current_revision_id,
                            current_revision_number, snapshot_activity_title,
                            snapshot_category_id, snapshot_category_nature,
                            snapshot_subtype, snapshot_declared_hours,
                            snapshot_realization_month, snapshot_realization_year,
                            snapshot_reference_semester,
                            snapshot_responsible_institution, snapshot_proof_type,
                            snapshot_project_condition, snapshot_project_name,
                            snapshot_scholarship_condition, academic_rule_version_id,
                            academic_rule_checksum, academic_calculation_snapshot,
                            document_date, deadline_policy_id, deadline_policy_version,
                            deadline_months, deadline_date, submitted_outside_deadline,
                            late_submission_justification
                        )
                        SELECT
                            %(certificate_id)s, d.metadata_id, %(file_id)s, d.user_id,
                            d.profile_id, d.course_id, d.grade_id, %(docente_status)s,
                            %(institutional_status)s, 0, %(submitted_at)s,
                            %(revision_id)s, %(revision_number)s, d.activity_title,
                            d.category_id, d.category_nature, d.subtype,
                            d.declared_hours, d.realization_month, d.realization_year,
                            d.reference_semester, d.responsible_institution,
                            d.proof_type, d.project_condition, d.project_name,
                            d.scholarship_condition, %(academic_rule_version_id)s,
                            %(academic_rule_checksum)s, %(academic_calculation_snapshot)s,
                            %(document_date)s, %(deadline_policy_id)s,
                            %(deadline_policy_version)s, %(deadline_months)s,
                            %(deadline_date)s, %(submitted_outside_deadline)s,
                            %(late_submission_justification)s
                        FROM sgi_certificate_metadata_drafts AS d
                        WHERE d.metadata_id = %(metadata_id)s AND d.user_id = %(user_id)s
                        """,
                        params,
                    )
                else:
                    cursor.execute(
                        """
                        UPDATE sgi_submitted_certificates AS submitted
                        SET file_id = %(file_id)s,
                            docente_status = 'SUBMETIDO',
                            institutional_status = 'SEM_ENCAMINHAMENTO_INSTITUCIONAL',
                            homologated_hours = 0, decision_justification = NULL,
                            decision_author_user_id = NULL, decided_at = NULL,
                            final_category_id = NULL, final_subtype = NULL,
                            submitted_at = %(submitted_at)s,
                            current_revision_id = %(revision_id)s,
                            current_revision_number = %(revision_number)s,
                            snapshot_activity_title = d.activity_title,
                            snapshot_category_id = d.category_id,
                            snapshot_category_nature = d.category_nature,
                            snapshot_subtype = d.subtype,
                            snapshot_declared_hours = d.declared_hours,
                            snapshot_realization_month = d.realization_month,
                            snapshot_realization_year = d.realization_year,
                            snapshot_reference_semester = d.reference_semester,
                            snapshot_responsible_institution = d.responsible_institution,
                            snapshot_proof_type = d.proof_type,
                            snapshot_project_condition = d.project_condition,
                            snapshot_project_name = d.project_name,
                            snapshot_scholarship_condition = d.scholarship_condition,
                            academic_rule_version_id = %(academic_rule_version_id)s,
                            academic_rule_checksum = %(academic_rule_checksum)s,
                            academic_calculation_snapshot = %(academic_calculation_snapshot)s,
                            document_date = %(document_date)s,
                            deadline_policy_id = %(deadline_policy_id)s,
                            deadline_policy_version = %(deadline_policy_version)s,
                            deadline_months = %(deadline_months)s,
                            deadline_date = %(deadline_date)s,
                            submitted_outside_deadline = %(submitted_outside_deadline)s,
                            late_submission_justification = %(late_submission_justification)s
                        FROM sgi_certificate_metadata_drafts AS d
                        WHERE submitted.certificate_id = %(certificate_id)s
                          AND submitted.current_revision_number = %(revision_number)s - 1
                          AND submitted.docente_status = 'DEVOLVIDO_PARA_CORRECAO'
                          AND d.metadata_id = submitted.metadata_id
                        """,
                        params,
                    )
                    if cursor.rowcount != 1:
                        raise CertificateVersionConflictError(
                            "A revisão corrente foi alterada durante o reenvio."
                        )
            self._append_audit_event(audit_event, connection)
            self._append_operational_messages(operational_messages, connection)
            connection.commit()
        return replace(certificate, version=int(version_row["version"]))

    def list_certificate_revisions_for_student(
        self, certificate_id: str, user_id: str
    ) -> list[CertificateRevision]:
        return self._list_certificate_revisions(
            certificate_id,
            "submitted.user_id = %(scope_id)s",
            user_id,
        )

    def list_certificate_revisions_by_course_ids(
        self, certificate_id: str, course_ids: tuple[str, ...]
    ) -> list[CertificateRevision]:
        if not course_ids:
            return []
        return self._list_certificate_revisions(
            certificate_id,
            "submitted.course_id = ANY(%(scope_ids)s)",
            course_ids,
        )

    def get_certificate_revision_file_for_student(
        self, certificate_id: str, revision_id: str, user_id: str,
        file_id: str | None = None,
    ) -> CertificateFileReference | None:
        return self._get_certificate_revision_file(
            certificate_id,
            revision_id,
            "submitted.user_id = %(scope_id)s",
            user_id,
            file_id,
        )

    def get_certificate_revision_file_by_course_ids(
        self, certificate_id: str, revision_id: str, course_ids: tuple[str, ...],
        file_id: str | None = None,
    ) -> CertificateFileReference | None:
        if not course_ids:
            return None
        return self._get_certificate_revision_file(
            certificate_id,
            revision_id,
            "submitted.course_id = ANY(%(scope_ids)s)",
            course_ids,
            file_id,
        )

    def _get_certificate_revision_file(
        self,
        certificate_id: str,
        revision_id: str,
        scope_clause: str,
        scope_value: str | tuple[str, ...],
        file_id: str | None,
    ) -> CertificateFileReference | None:
        file_clause = (
            "revision_file.position = 1"
            if file_id is None
            else "revision_file.file_id = %(file_id)s"
        )
        query = f"""
        SELECT revision_file.file_id, revision.metadata_id, revision.user_id,
               revision_file.original_filename, revision_file.storage_reference,
               revision_file.content_hash_algorithm, revision_file.content_hash,
               revision_file.file_extension AS extension,
               revision_file.file_size_bytes AS size_bytes,
               revision_file.file_mime_type AS mime_type,
               revision_file.file_uploaded_at AS uploaded_at,
               revision_file.position AS draft_position
        FROM sgi_certificate_revisions AS revision
        JOIN sgi_certificate_revision_files AS revision_file
          ON revision_file.revision_id = revision.revision_id
        JOIN sgi_submitted_certificates AS submitted
          ON submitted.certificate_id = revision.certificate_id
        JOIN sgi_courses AS course
          ON course.course_id = submitted.course_id AND course.active = TRUE
        JOIN sgi_curriculum_grades AS grade
          ON grade.grade_id = submitted.grade_id
         AND grade.course_id = submitted.course_id AND grade.active = TRUE
        WHERE revision.certificate_id = %(certificate_id)s
          AND revision.revision_id = %(revision_id)s
          AND {file_clause}
          AND {scope_clause}
        """
        params: dict[str, object] = {
            "certificate_id": certificate_id,
            "revision_id": revision_id,
        }
        if file_id is not None:
            params["file_id"] = file_id
        if isinstance(scope_value, tuple):
            params["scope_ids"] = list(scope_value)
        else:
            params["scope_id"] = scope_value
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(query, params).fetchone()
        if row is None:
            return None
        return self._certificate_file_reference_from_record(row)

    def _list_certificate_revisions(
        self,
        certificate_id: str,
        scope_clause: str,
        scope_value: str | tuple[str, ...],
    ) -> list[CertificateRevision]:
        query = f"""
        SELECT revision.*, submitted.current_revision_id,
               COALESCE((
                   SELECT jsonb_agg(jsonb_build_object(
                       'file_id', rf.file_id, 'position', rf.position,
                       'original_filename', rf.original_filename,
                       'extension', rf.file_extension,
                       'size_bytes', rf.file_size_bytes,
                       'mime_type', rf.file_mime_type,
                       'uploaded_at', rf.file_uploaded_at
                   ) ORDER BY rf.position)
                   FROM sgi_certificate_revision_files AS rf
                   WHERE rf.revision_id = revision.revision_id
               ), '[]'::jsonb) AS files
        FROM sgi_certificate_revisions AS revision
        JOIN sgi_submitted_certificates AS submitted
          ON submitted.certificate_id = revision.certificate_id
        WHERE revision.certificate_id = %(certificate_id)s
          AND {scope_clause}
        ORDER BY revision.revision_number DESC, revision.revision_id DESC
        """
        params: dict[str, object] = {"certificate_id": certificate_id}
        if isinstance(scope_value, tuple):
            params["scope_ids"] = list(scope_value)
        else:
            params["scope_id"] = scope_value
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._certificate_revision_from_record(row) for row in rows]

    def list_certificate_timeline_for_student(
        self, certificate_id: str, user_id: str
    ) -> list[AcademicTimelineEntry]:
        return self._list_certificate_timeline(
            certificate_id,
            user_id=user_id,
            course_ids=None,
            include_docente=True,
            include_institutional=True,
        )

    def list_certificate_timeline_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
        *,
        include_docente: bool,
        include_institutional: bool,
    ) -> list[AcademicTimelineEntry]:
        if not course_ids or not (include_docente or include_institutional):
            return []
        return self._list_certificate_timeline(
            certificate_id,
            user_id=None,
            course_ids=course_ids,
            include_docente=include_docente,
            include_institutional=include_institutional,
        )

    def _list_certificate_timeline(
        self,
        certificate_id: str,
        *,
        user_id: str | None,
        course_ids: tuple[str, ...] | None,
        include_docente: bool,
        include_institutional: bool,
    ) -> list[AcademicTimelineEntry]:
        scope = (
            "submitted.user_id = %(user_id)s"
            if user_id is not None
            else "submitted.course_id = ANY(%(course_ids)s)"
        )
        parts: list[str] = []
        if include_docente:
            parts.append(
                """
                SELECT history.history_id AS event_id, history.certificate_id,
                       history.revision_id, 'DOCENTE' AS axis,
                       history.previous_value AS previous_state,
                       history.new_value AS new_state,
                       history.responsible_user_id AS author_user_id,
                       account.name AS author_name, history.reason,
                       history.changed_at AS occurred_at
                FROM sgi_certificate_status_history AS history
                JOIN sgi_submitted_certificates AS submitted
                  ON submitted.certificate_id = history.certificate_id
                LEFT JOIN sgi_user_accounts AS account
                  ON account.user_id = history.responsible_user_id
                WHERE history.certificate_id = %(certificate_id)s
                  AND history.status_type = 'docente' AND """ + scope
            )
        if include_institutional:
            parts.append(
                """
                SELECT forwarding.forwarding_id AS event_id,
                       forwarding.certificate_id, forwarding.revision_id,
                       'INSTITUCIONAL' AS axis,
                       LAG(forwarding.status) OVER (
                           PARTITION BY forwarding.certificate_id
                           ORDER BY forwarding.registered_at, forwarding.forwarding_id
                       ) AS previous_state,
                       forwarding.status AS new_state,
                       forwarding.responsible_user_id AS author_user_id,
                       account.name AS author_name, NULL::TEXT AS reason,
                       forwarding.registered_at AS occurred_at
                FROM sgi_institutional_forwardings AS forwarding
                JOIN sgi_submitted_certificates AS submitted
                  ON submitted.certificate_id = forwarding.certificate_id
                LEFT JOIN sgi_user_accounts AS account
                  ON account.user_id = forwarding.responsible_user_id
                WHERE forwarding.certificate_id = %(certificate_id)s AND """ + scope
            )
        query = "SELECT * FROM (" + " UNION ALL ".join(parts) + ") AS timeline " \
            "ORDER BY occurred_at ASC, axis ASC, event_id ASC"
        params: dict[str, object] = {"certificate_id": certificate_id}
        if user_id is not None:
            params["user_id"] = user_id
        else:
            params["course_ids"] = list(course_ids or ())
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._academic_timeline_entry_from_record(row) for row in rows]

    def list_submitted_certificates_by_user_id(
        self,
        user_id: str,
    ) -> list[SubmittedCertificateSummary]:
        query = """
        SELECT
            submitted.certificate_id,
            submitted.user_id,
            submitted.course_id,
            submitted.grade_id,
            submitted.metadata_id,
            submitted.file_id,
            submitted.course_id,
            submitted.grade_id,
            submitted.docente_status,
            submitted.institutional_status,
            submitted.homologated_hours,
            submitted.submitted_at,
            submitted.withdrawn_at,
            COALESCE(submitted.final_category_id, revision.category_id) AS category_id,
            revision.category_id AS proposed_category_id,
            submitted.final_category_id,
            revision.category_nature AS category_nature,
            COALESCE(submitted.final_subtype, revision.subtype) AS subtype,
            revision.subtype AS proposed_subtype,
            submitted.final_subtype,
            revision.unit_count,
            revision.potential_hours,
            revision.potential_rule,
            revision.activity_title,
            revision.declared_hours,
            revision.realization_month,
            revision.realization_year,
            revision.reference_semester,
            revision.responsible_institution,
            revision.proof_type,
            revision.original_filename,
            submitted.current_revision_id AS revision_id,
            submitted.current_revision_number AS revision_number,
            revision.project_condition,
            revision.project_name,
            revision.scholarship_condition
            ,COALESCE((
                SELECT jsonb_agg(jsonb_build_object(
                    'file_id', rf.file_id, 'position', rf.position,
                    'original_filename', rf.original_filename,
                    'extension', rf.file_extension, 'size_bytes', rf.file_size_bytes,
                    'mime_type', rf.file_mime_type, 'uploaded_at', rf.file_uploaded_at
                ) ORDER BY rf.position)
                FROM sgi_certificate_revision_files AS rf
                WHERE rf.revision_id = revision.revision_id
            ), '[]'::jsonb) AS files
        FROM sgi_submitted_certificates AS submitted
        INNER JOIN sgi_certificate_metadata_drafts AS metadata
            ON metadata.metadata_id = submitted.metadata_id
            AND metadata.user_id = submitted.user_id
            AND metadata.profile_id = submitted.profile_id
            AND metadata.course_id = submitted.course_id
            AND metadata.grade_id = submitted.grade_id
        INNER JOIN sgi_certificate_revisions AS revision
            ON revision.revision_id = submitted.current_revision_id
        INNER JOIN sgi_certificate_file_references AS file_reference
            ON file_reference.file_id = submitted.file_id
            AND file_reference.user_id = submitted.user_id
            AND file_reference.metadata_id = submitted.metadata_id
        INNER JOIN sgi_academic_profiles AS profile
            ON profile.profile_id = submitted.profile_id
            AND profile.user_id = submitted.user_id
            AND profile.course_id = submitted.course_id
            AND profile.grade_id = submitted.grade_id
        WHERE submitted.user_id = %(user_id)s
          AND revision.category_nature = 'AC'
        ORDER BY submitted.submitted_at DESC, submitted.certificate_id DESC
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"user_id": user_id})
                rows = cursor.fetchall()

        return [self._submitted_certificate_summary_from_record(row) for row in rows]

    def list_submitted_certificates_by_course_ids(
        self,
        course_ids: tuple[str, ...],
        *,
        filters: ValidatorQueueFilters,
        limit: int,
    ) -> list[ValidatorQueueCertificateSummary]:
        if not course_ids:
            return []

        where_conditions = ["submitted.course_id = ANY(%(course_ids)s)"]
        params: dict[str, object] = {
            "course_ids": list(course_ids),
            "limit": limit,
        }
        if filters.student is not None:
            where_conditions.append(
                """
                (
                    account.name ILIKE %(student)s ESCAPE '!'
                    OR profile.enrollment ILIKE %(student)s ESCAPE '!'
                )
                """
            )
            params["student"] = _like_filter(filters.student)
        if filters.reference_semester is not None:
            where_conditions.append("revision.reference_semester = %(reference_semester)s")
            params["reference_semester"] = filters.reference_semester
        if filters.category_nature is not None:
            where_conditions.append("revision.category_nature = %(category_nature)s")
            params["category_nature"] = filters.category_nature.value
        if filters.grade is not None:
            where_conditions.append("grade.name ILIKE %(grade)s ESCAPE '!'")
            params["grade"] = _like_filter(filters.grade)
        if filters.docente_status is not None:
            where_conditions.append("submitted.docente_status = %(docente_status)s")
            params["docente_status"] = filters.docente_status.value
        if filters.institutional_status is not None:
            where_conditions.append(
                "submitted.institutional_status = %(institutional_status)s"
            )
            params["institutional_status"] = filters.institutional_status.value

        query = """
        SELECT
            submitted.certificate_id,
            submitted.user_id,
            submitted.course_id,
            submitted.grade_id,
            submitted.docente_status,
            submitted.institutional_status,
            submitted.homologated_hours,
            submitted.submitted_at,
            submitted.current_revision_id AS revision_id,
            submitted.current_revision_number AS revision_number,
            COALESCE(submitted.final_category_id, revision.category_id) AS category_id,
            revision.category_id AS proposed_category_id,
            submitted.final_category_id,
            revision.category_nature AS category_nature,
            COALESCE(submitted.final_subtype, revision.subtype) AS subtype,
            revision.subtype AS proposed_subtype,
            submitted.final_subtype,
            revision.unit_count,
            revision.potential_hours,
            revision.potential_rule,
            revision.activity_title,
            revision.declared_hours,
            revision.realization_month,
            revision.realization_year,
            revision.reference_semester,
            account.name AS student_name,
            profile.enrollment AS student_enrollment,
            course.name AS course_name,
            course.code AS course_code,
            grade.name AS grade_name
        FROM sgi_submitted_certificates AS submitted
        INNER JOIN sgi_certificate_metadata_drafts AS metadata
            ON metadata.metadata_id = submitted.metadata_id
            AND metadata.user_id = submitted.user_id
            AND metadata.course_id = submitted.course_id
            AND metadata.grade_id = submitted.grade_id
        INNER JOIN sgi_certificate_revisions AS revision
            ON revision.revision_id = submitted.current_revision_id
        INNER JOIN sgi_academic_profiles AS profile
            ON profile.profile_id = submitted.profile_id
            AND profile.user_id = submitted.user_id
            AND profile.course_id = submitted.course_id
            AND profile.grade_id = submitted.grade_id
        INNER JOIN sgi_user_accounts AS account
            ON account.user_id = submitted.user_id
        INNER JOIN sgi_courses AS course
            ON course.course_id = submitted.course_id
            AND course.active = TRUE
        INNER JOIN sgi_curriculum_grades AS grade
            ON grade.grade_id = submitted.grade_id
            AND grade.course_id = submitted.course_id
            AND grade.active = TRUE
        WHERE {where_clause}
        ORDER BY submitted.submitted_at DESC, submitted.certificate_id DESC
        LIMIT %(limit)s
        """.format(where_clause="\n          AND ".join(where_conditions))

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, params)
                rows = cursor.fetchall()

        return [
            self._validator_queue_certificate_summary_from_record(row)
            for row in rows
        ]

    def get_validator_certificate_detail_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
    ) -> ValidatorCertificateDetail | None:
        if not course_ids:
            return None

        query = """
        SELECT
            submitted.certificate_id,
            submitted.user_id,
            submitted.course_id,
            submitted.grade_id,
            submitted.docente_status,
            submitted.institutional_status,
            submitted.homologated_hours,
            submitted.decision_justification,
            decision_author.name AS decision_author_name,
            submitted.decided_at,
            submitted.submitted_at,
            submitted.current_revision_id AS revision_id,
            submitted.current_revision_number AS revision_number,
            revision.project_condition,
            revision.project_name,
            revision.scholarship_condition,
            COALESCE(submitted.final_category_id, revision.category_id) AS category_id,
            revision.category_id AS proposed_category_id,
            submitted.final_category_id,
            revision.category_nature AS category_nature,
            COALESCE(submitted.final_subtype, revision.subtype) AS subtype,
            revision.subtype AS proposed_subtype,
            submitted.final_subtype,
            revision.unit_count,
            revision.potential_hours,
            revision.potential_rule,
            revision.activity_title,
            revision.declared_hours,
            revision.realization_month,
            revision.realization_year,
            revision.reference_semester,
            revision.responsible_institution,
            revision.proof_type,
            revision.original_filename,
            revision.file_extension,
            revision.file_size_bytes,
            revision.file_mime_type,
            revision.file_uploaded_at,
            account.name AS student_name,
            profile.enrollment AS student_enrollment,
            course.name AS course_name,
            course.code AS course_code,
            grade.name AS grade_name,
            institutional_forwarding.protocol_reference AS institutional_protocol_reference,
            institutional_forwarding.forwarded_at AS institutional_forwarded_at,
            institutional_forwarding.registered_at AS institutional_forwarding_registered_at,
            institutional_forwarding.responsible_name AS institutional_forwarding_responsible_name
            ,COALESCE((
                SELECT jsonb_agg(jsonb_build_object(
                    'file_id', rf.file_id, 'position', rf.position,
                    'original_filename', rf.original_filename,
                    'extension', rf.file_extension, 'size_bytes', rf.file_size_bytes,
                    'mime_type', rf.file_mime_type, 'uploaded_at', rf.file_uploaded_at
                ) ORDER BY rf.position)
                FROM sgi_certificate_revision_files AS rf
                WHERE rf.revision_id = revision.revision_id
            ), '[]'::jsonb) AS files
        FROM sgi_submitted_certificates AS submitted
        INNER JOIN sgi_certificate_metadata_drafts AS metadata
            ON metadata.metadata_id = submitted.metadata_id
            AND metadata.user_id = submitted.user_id
            AND metadata.course_id = submitted.course_id
            AND metadata.grade_id = submitted.grade_id
        INNER JOIN sgi_certificate_revisions AS revision
            ON revision.revision_id = submitted.current_revision_id
        INNER JOIN sgi_certificate_file_references AS file_reference
            ON file_reference.file_id = submitted.file_id
            AND file_reference.metadata_id = submitted.metadata_id
            AND file_reference.user_id = submitted.user_id
        INNER JOIN sgi_academic_profiles AS profile
            ON profile.profile_id = submitted.profile_id
            AND profile.user_id = submitted.user_id
            AND profile.course_id = submitted.course_id
            AND profile.grade_id = submitted.grade_id
        INNER JOIN sgi_user_accounts AS account
            ON account.user_id = submitted.user_id
        INNER JOIN sgi_courses AS course
            ON course.course_id = submitted.course_id
            AND course.active = TRUE
        INNER JOIN sgi_curriculum_grades AS grade
            ON grade.grade_id = submitted.grade_id
            AND grade.course_id = submitted.course_id
            AND grade.active = TRUE
        LEFT JOIN sgi_user_accounts AS decision_author
            ON decision_author.user_id = submitted.decision_author_user_id
        LEFT JOIN LATERAL (
            SELECT
                forwarding.protocol_reference,
                forwarding.forwarded_at,
                forwarding.registered_at,
                forwarding_responsible.name AS responsible_name
            FROM sgi_institutional_forwardings AS forwarding
            LEFT JOIN sgi_user_accounts AS forwarding_responsible
                ON forwarding_responsible.user_id = forwarding.responsible_user_id
            WHERE forwarding.certificate_id = submitted.certificate_id
            ORDER BY forwarding.registered_at DESC, forwarding.forwarding_id DESC
            LIMIT 1
        ) AS institutional_forwarding ON TRUE
        WHERE submitted.certificate_id = %(certificate_id)s
          AND submitted.course_id = ANY(%(course_ids)s)
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "certificate_id": certificate_id,
                        "course_ids": list(course_ids),
                    },
                )
                row = cursor.fetchone()

        if row is None:
            return None
        decision_history = self._list_certificate_decision_history(certificate_id)
        return self._validator_certificate_detail_from_record(
            row,
            decision_history=decision_history,
        )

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
        operational_messages: tuple[tuple[NotificationOutboxItem, Task], ...] = (),
    ) -> ValidatorCertificateDetail | None:
        if not course_ids:
            return None

        select_current_query = """
        SELECT docente_status, current_revision_id
        FROM sgi_submitted_certificates
        WHERE certificate_id = %(certificate_id)s
          AND course_id = ANY(%(course_ids)s)
        FOR UPDATE
        """

        update_query = """
        UPDATE sgi_submitted_certificates
        SET
            docente_status = %(docente_status)s,
            homologated_hours = %(homologated_hours)s,
            decision_justification = %(decision_justification)s,
            decision_author_user_id = %(decision_author_user_id)s,
            decided_at = %(decided_at)s
            , final_category_id = %(final_category_id)s
            , final_subtype = %(final_subtype)s
        WHERE certificate_id = %(certificate_id)s
          AND course_id = ANY(%(course_ids)s)
        RETURNING certificate_id
        """

        insert_history_query = """
        INSERT INTO sgi_certificate_status_history (
            history_id,
            certificate_id,
            status_type,
            previous_value,
            new_value,
            responsible_user_id,
            reason,
            changed_at,
            homologated_hours
            , final_category_id
            , final_subtype
            , revision_id
        ) VALUES (
            %(history_id)s,
            %(certificate_id)s,
            'docente',
            %(previous_value)s,
            %(new_value)s,
            %(responsible_user_id)s,
            %(reason)s,
            %(changed_at)s,
            %(history_homologated_hours)s
            , %(final_category_id)s
            , %(final_subtype)s
            , %(revision_id)s
        )
        """

        hour_generating_statuses = {
            CertificateDocenteStatus.VALIDADO,
            CertificateDocenteStatus.VALIDADO_PARCIAL,
        }
        history_homologated_hours = (
            homologated_hours if docente_status in hour_generating_statuses else None
        )

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    select_current_query,
                    {
                        "certificate_id": certificate_id,
                        "course_ids": list(course_ids),
                    },
                )
                current_row = cursor.fetchone()
                if current_row is None:
                    connection.rollback()
                    return None
                if str(current_row["current_revision_id"]) != expected_revision_id:
                    raise CertificateVersionConflictError(
                        "A revisão corrente foi alterada durante a decisão docente."
                    )

                cursor.execute(
                    update_query,
                    {
                        "certificate_id": certificate_id,
                        "course_ids": list(course_ids),
                        "docente_status": docente_status.value,
                        "homologated_hours": homologated_hours,
                        "decision_justification": decision_justification,
                        "decision_author_user_id": decision_author_user_id,
                        "decided_at": decided_at,
                        "final_category_id": final_category_id,
                        "final_subtype": final_subtype,
                        "revision_id": str(current_row["current_revision_id"]),
                    },
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    return None

                cursor.execute(
                    """
                    UPDATE sgi_certificate_metadata_drafts AS draft
                    SET lifecycle_status = %(lifecycle_status)s,
                        version = CASE WHEN version IS NULL THEN NULL ELSE version + 1 END,
                        updated_at = %(decided_at)s
                    FROM sgi_submitted_certificates AS submitted
                    WHERE submitted.certificate_id = %(certificate_id)s
                      AND draft.metadata_id = submitted.metadata_id
                    """,
                    {
                        "certificate_id": certificate_id,
                        "lifecycle_status": (
                            "CORRECTION"
                            if docente_status == CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO
                            else "SUBMITTED"
                        ),
                        "decided_at": decided_at,
                    },
                )

                cursor.execute(
                    insert_history_query,
                    {
                        "history_id": str(uuid4()),
                        "certificate_id": certificate_id,
                        "previous_value": str(current_row["docente_status"]),
                        "new_value": docente_status.value,
                        "responsible_user_id": decision_author_user_id,
                        "reason": decision_justification,
                        "changed_at": decided_at,
                        "history_homologated_hours": history_homologated_hours,
                        "final_category_id": final_category_id,
                        "final_subtype": final_subtype,
                        "revision_id": str(current_row["current_revision_id"]),
                    },
                )
            self._append_audit_event(audit_event, connection)
            self._append_operational_messages(operational_messages, connection)
            connection.commit()

        return self.get_validator_certificate_detail_by_course_ids(
            certificate_id,
            course_ids,
        )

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
        operational_messages: tuple[tuple[NotificationOutboxItem, Task], ...] = (),
    ) -> ValidatorCertificateDetail | None:
        if not course_ids:
            return None

        select_current_query = """
        SELECT
            docente_status,
            institutional_status,
            homologated_hours,
            current_revision_id
        FROM sgi_submitted_certificates
        WHERE certificate_id = %(certificate_id)s
          AND course_id = ANY(%(course_ids)s)
        FOR UPDATE
        """

        update_query = """
        UPDATE sgi_submitted_certificates
        SET institutional_status = %(institutional_status)s
        WHERE certificate_id = %(certificate_id)s
          AND course_id = ANY(%(course_ids)s)
        RETURNING certificate_id
        """

        insert_forwarding_query = """
        INSERT INTO sgi_institutional_forwardings (
            forwarding_id,
            certificate_id,
            responsible_user_id,
            protocol_reference,
            forwarded_at,
            registered_at,
            status,
            revision_id
        ) VALUES (
            %(forwarding_id)s,
            %(certificate_id)s,
            %(responsible_user_id)s,
            %(protocol_reference)s,
            %(forwarded_at)s,
            %(registered_at)s,
            %(status)s,
            %(revision_id)s
        )
        """

        eligible_statuses = {
            CertificateDocenteStatus.VALIDADO.value,
            CertificateDocenteStatus.VALIDADO_PARCIAL.value,
        }
        new_status = CertificateInstitutionalStatus.ENCAMINHADO_PARA_TRAMITACAO

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    select_current_query,
                    {
                        "certificate_id": certificate_id,
                        "course_ids": list(course_ids),
                    },
                )
                current_row = cursor.fetchone()
                if current_row is None:
                    connection.rollback()
                    return None

                if str(current_row["docente_status"]) not in eligible_statuses:
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Apenas certificado com decisão docente aproveitável pode ser encaminhado."
                    )
                if int(current_row["homologated_hours"]) < 1:
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Certificado sem carga homologada não pode ser encaminhado."
                    )
                if (
                    str(current_row["institutional_status"])
                    != CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL.value
                ):
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Encaminhamento institucional já registrado para este certificado."
                    )

                cursor.execute(
                    update_query,
                    {
                        "certificate_id": certificate_id,
                        "course_ids": list(course_ids),
                        "institutional_status": new_status.value,
                    },
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    return None

                cursor.execute(
                    insert_forwarding_query,
                    {
                        "forwarding_id": str(uuid4()),
                        "certificate_id": certificate_id,
                        "responsible_user_id": responsible_user_id,
                        "protocol_reference": protocol_reference,
                        "forwarded_at": forwarded_at,
                        "registered_at": registered_at,
                        "status": new_status.value,
                        "revision_id": str(current_row["current_revision_id"]),
                    },
                )
            self._append_audit_event(audit_event, connection)
            self._append_operational_messages(operational_messages, connection)
            connection.commit()

        return self.get_validator_certificate_detail_by_course_ids(
            certificate_id,
            course_ids,
        )

    def update_validator_institutional_status_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
        *,
        institutional_status: ValidatorInstitutionalStatusUpdate,
        responsible_user_id: str,
        registered_at: datetime,
        audit_event: AuditEvent,
        operational_messages: tuple[tuple[NotificationOutboxItem, Task], ...] = (),
    ) -> ValidatorCertificateDetail | None:
        if not course_ids:
            return None

        select_current_query = """
        SELECT
            submitted.docente_status,
            submitted.institutional_status,
            submitted.homologated_hours,
            submitted.current_revision_id,
            institutional_forwarding.protocol_reference,
            institutional_forwarding.forwarded_at
        FROM sgi_submitted_certificates AS submitted
        LEFT JOIN LATERAL (
            SELECT
                forwarding.protocol_reference,
                forwarding.forwarded_at
            FROM sgi_institutional_forwardings AS forwarding
            WHERE forwarding.certificate_id = submitted.certificate_id
            ORDER BY forwarding.registered_at DESC, forwarding.forwarding_id DESC
            LIMIT 1
        ) AS institutional_forwarding ON TRUE
        WHERE submitted.certificate_id = %(certificate_id)s
          AND submitted.course_id = ANY(%(course_ids)s)
        FOR UPDATE OF submitted
        """

        update_query = """
        UPDATE sgi_submitted_certificates
        SET institutional_status = %(institutional_status)s
        WHERE certificate_id = %(certificate_id)s
          AND course_id = ANY(%(course_ids)s)
        RETURNING certificate_id
        """

        insert_forwarding_query = """
        INSERT INTO sgi_institutional_forwardings (
            forwarding_id,
            certificate_id,
            responsible_user_id,
            protocol_reference,
            forwarded_at,
            registered_at,
            status,
            revision_id
        ) VALUES (
            %(forwarding_id)s,
            %(certificate_id)s,
            %(responsible_user_id)s,
            %(protocol_reference)s,
            %(forwarded_at)s,
            %(registered_at)s,
            %(status)s,
            %(revision_id)s
        )
        """

        requested_status = institutional_status.status
        eligible_docente_statuses = {
            CertificateDocenteStatus.VALIDADO.value,
            CertificateDocenteStatus.VALIDADO_PARCIAL.value,
        }

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    select_current_query,
                    {
                        "certificate_id": certificate_id,
                        "course_ids": list(course_ids),
                    },
                )
                current_row = cursor.fetchone()
                if current_row is None:
                    connection.rollback()
                    return None

                if str(current_row["docente_status"]) not in eligible_docente_statuses:
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Acompanhamento institucional exige decisão docente aproveitável."
                    )
                if int(current_row["homologated_hours"]) < 1:
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Certificado sem carga homologada não pode avançar no eixo institucional."
                    )
                if current_row["forwarded_at"] is None:
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Registre o encaminhamento institucional antes de atualizar o status."
                    )

                current_status = CertificateInstitutionalStatus(
                    str(current_row["institutional_status"])
                )
                if current_status == requested_status:
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Status institucional já registrado para este certificado."
                    )
                if (
                    current_status
                    == CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL
                ):
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Registre o encaminhamento institucional antes de atualizar o status."
                    )
                if (
                    current_status
                    == CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
                ):
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Certificado já confirmado academicamente."
                    )
                if (
                    current_status
                    == CertificateInstitutionalStatus.AGUARDANDO_CONFIRMACAO_IDUFF
                    and requested_status
                    != CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
                ):
                    connection.rollback()
                    raise InvalidInstitutionalForwardingError(
                        "Após aguardar confirmação, apenas a confirmação acadêmica pode ser registrada."
                    )

                cursor.execute(
                    update_query,
                    {
                        "certificate_id": certificate_id,
                        "course_ids": list(course_ids),
                        "institutional_status": requested_status.value,
                    },
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    return None

                cursor.execute(
                    insert_forwarding_query,
                    {
                        "forwarding_id": str(uuid4()),
                        "certificate_id": certificate_id,
                        "responsible_user_id": responsible_user_id,
                        "protocol_reference": current_row["protocol_reference"],
                        "forwarded_at": current_row["forwarded_at"],
                        "registered_at": registered_at,
                        "status": requested_status.value,
                        "revision_id": str(current_row["current_revision_id"]),
                    },
                )
            self._append_audit_event(audit_event, connection)
            self._append_operational_messages(operational_messages, connection)
            connection.commit()

        return self.get_validator_certificate_detail_by_course_ids(
            certificate_id,
            course_ids,
        )

    def _list_certificate_decision_history(
        self,
        certificate_id: str,
    ) -> tuple[ValidatorCertificateDecisionHistoryEntry, ...]:
        query = """
        SELECT
            history.status_type,
            history.previous_value,
            history.new_value,
            responsible.name AS responsible_name,
            history.reason,
            history.changed_at,
            history.homologated_hours,
            history.final_category_id,
            history.final_subtype,
            history.revision_id
        FROM sgi_certificate_status_history AS history
        LEFT JOIN sgi_user_accounts AS responsible
            ON responsible.user_id = history.responsible_user_id
        WHERE history.certificate_id = %(certificate_id)s
          AND history.status_type = 'docente'
        ORDER BY history.changed_at DESC, history.history_id DESC
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"certificate_id": certificate_id})
                rows = cursor.fetchall()

        return tuple(
            self._certificate_decision_history_entry_from_record(row)
            for row in rows
        )

    def get_validator_certificate_file_by_course_ids(
        self,
        certificate_id: str,
        course_ids: tuple[str, ...],
        file_id: str | None = None,
    ) -> CertificateFileReference | None:
        if not course_ids:
            return None

        file_clause = (
            "revision_file.position = 1"
            if file_id is None
            else "revision_file.file_id = %(file_id)s"
        )
        query = f"""
        SELECT
            revision_file.file_id,
            revision.metadata_id,
            revision.user_id,
            revision_file.original_filename,
            revision_file.storage_reference,
            revision_file.content_hash_algorithm,
            revision_file.content_hash,
            revision_file.file_extension AS extension,
            revision_file.file_size_bytes AS size_bytes,
            revision_file.file_mime_type AS mime_type,
            revision_file.file_uploaded_at AS uploaded_at,
            revision_file.position AS draft_position
        FROM sgi_submitted_certificates AS submitted
        INNER JOIN sgi_certificate_revisions AS revision
            ON revision.revision_id = submitted.current_revision_id
        INNER JOIN sgi_certificate_revision_files AS revision_file
            ON revision_file.revision_id = revision.revision_id
        INNER JOIN sgi_courses AS course
            ON course.course_id = submitted.course_id
            AND course.active = TRUE
        INNER JOIN sgi_curriculum_grades AS grade
            ON grade.grade_id = submitted.grade_id
            AND grade.course_id = submitted.course_id
            AND grade.active = TRUE
        WHERE submitted.certificate_id = %(certificate_id)s
          AND submitted.course_id = ANY(%(course_ids)s)
          AND {file_clause}
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                params: dict[str, object] = {
                    "certificate_id": certificate_id,
                    "course_ids": list(course_ids),
                }
                if file_id is not None:
                    params["file_id"] = file_id
                cursor.execute(query, params)
                row = cursor.fetchone()

        if row is None:
            return None
        return self._certificate_file_reference_from_record(row)

    def _academic_profile_from_record(
        self,
        row: dict[str, object],
    ) -> AcademicProfile:
        return AcademicProfile(
            profile_id=str(row["profile_id"]),
            user_id=str(row["user_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            enrollment=str(row["enrollment"]),
            current_period=int(row["current_period"]),
            academic_status=AcademicStatus(str(row["academic_status"])),
            admission_year=int(row["admission_year"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _course_from_record(self, row: dict[str, object]) -> Course:
        return Course(
            course_id=str(row["course_id"]),
            name=str(row["name"]),
            code=str(row["code"]),
            active=bool(row["active"]),
            administrative_status=AcademicCatalogState(
                str(row.get("administrative_status") or ("ACTIVE" if row["active"] else "INACTIVE"))
            ),
        )

    def _curriculum_grade_from_record(
        self,
        row: dict[str, object],
    ) -> CurriculumGrade:
        return CurriculumGrade(
            grade_id=str(row["grade_id"]),
            course_id=str(row["course_id"]),
            name=str(row["name"]),
            active=bool(row["active"]),
            admission_year_start=(
                int(row["admission_year_start"])
                if row.get("admission_year_start") is not None else None
            ),
            admission_year_end=(
                int(row["admission_year_end"])
                if row.get("admission_year_end") is not None else None
            ),
        )

    def _curricular_requirement_from_record(
        self,
        row: dict[str, object],
    ) -> CurricularRequirement:
        return CurricularRequirement(
            requirement_id=str(row["requirement_id"]),
            grade_id=str(row["grade_id"]),
            nature=CurricularRequirementNature(str(row["nature"])),
            required_hours=int(row["required_hours"]),
            mandatory=bool(row["mandatory"]),
            active=bool(row["active"]),
        )

    def _activity_subcategory_from_record(
        self,
        row: dict[str, object],
    ) -> ActivitySubcategory:
        return ActivitySubcategory(
            subcategory_id=str(row["subcategory_id"]),
            course_id=str(row["course_id"]),
            category_id=str(row["category_id"]),
            name=str(row["name"]),
            description=(
                str(row["description"])
                if row["description"] is not None
                else None
            ),
            active=bool(row["active"]),
        )

    def _activity_category_from_record(
        self,
        row: dict[str, object],
        *,
        subcategories: tuple[ActivitySubcategory, ...],
    ) -> ActivityCategory:
        return ActivityCategory(
            category_id=str(row["category_id"]),
            course_id=str(row["course_id"]),
            name=str(row["name"]),
            nature=CurricularRequirementNature(str(row["nature"])),
            description=(
                str(row["description"])
                if row["description"] is not None
                else None
            ),
            active=bool(row["active"]),
            requires_manual_review=bool(row["requires_manual_review"]),
            subcategories=subcategories,
        )

    def _curricular_rule_from_record(
        self,
        row: dict[str, object],
    ) -> CurricularRule:
        return CurricularRule(
            rule_id=str(row["rule_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            nature=CurricularRequirementNature(str(row["nature"])),
            category_id=str(row["category_id"]),
            subtype=str(row["subtype"]) if row["subtype"] is not None else None,
            admission_year_start=(
                int(row["admission_year_start"])
                if row["admission_year_start"] is not None
                else None
            ),
            admission_year_end=(
                int(row["admission_year_end"])
                if row["admission_year_end"] is not None
                else None
            ),
            limit_type=CurricularRuleLimitType(str(row["limit_type"])),
            limit_hours=int(row["limit_hours"]),
            limit_unit=CurricularRuleLimitUnit(str(row["limit_unit"])),
            requires_formal_proof=bool(row["requires_formal_proof"]),
            allows_unlisted=bool(row["allows_unlisted"]),
            active=bool(row["active"]),
        )

    def _validator_course_assignment_from_record(
        self,
        row: dict[str, object],
    ) -> ValidatorCourseAssignment:
        return ValidatorCourseAssignment(
            assignment_id=str(row["assignment_id"]),
            user_id=str(row["user_id"]),
            course_id=str(row["course_id"]),
            can_parameterize_rules=bool(row["can_parameterize_rules"]),
            active=bool(row["active"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            valid_from=row.get("valid_from"),
            valid_to=row.get("valid_to"),
        )

    def _certificate_metadata_draft_from_record(
        self,
        row: dict[str, object],
    ) -> CertificateMetadataDraft:
        return CertificateMetadataDraft(
            metadata_id=str(row["metadata_id"]),
            user_id=str(row["user_id"]),
            profile_id=str(row["profile_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            category_id=str(row["category_id"]),
            category_nature=CurricularRequirementNature(str(row["category_nature"])),
            subtype=str(row["subtype"]) if row["subtype"] is not None else None,
            activity_title=str(row["activity_title"]),
            declared_hours=int(row["declared_hours"]),
            realization_month=int(row["realization_month"]),
            realization_year=int(row["realization_year"]),
            reference_semester=str(row["reference_semester"]),
            responsible_institution=str(row["responsible_institution"]),
            proof_type=str(row["proof_type"]),
            status=CertificateMetadataStatus(str(row["status"])),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            unit_count=(
                int(row["unit_count"]) if row.get("unit_count") is not None else None
            ),
            potential_hours=(
                int(row["potential_hours"])
                if row.get("potential_hours") is not None else None
            ),
            potential_rule=str(row.get("potential_rule") or ""),
            version=int(row["version"]) if row.get("version") is not None else None,
            lifecycle_status=(
                CertificateDraftLifecycle(str(row["lifecycle_status"]))
                if row.get("lifecycle_status") is not None else None
            ),
            withdrawn_at=row.get("withdrawn_at"),
            project_condition=(
                ProjectCondition(str(row["project_condition"]))
                if row.get("project_condition") is not None else None
            ),
            project_name=(str(row["project_name"]) if row.get("project_name") is not None else None),
            scholarship_condition=(
                ScholarshipCondition(str(row["scholarship_condition"]))
                if row.get("scholarship_condition") is not None else None
            ),
        )

    def _certificate_file_reference_from_record(
        self,
        row: dict[str, object],
    ) -> CertificateFileReference:
        return CertificateFileReference(
            file_id=str(row["file_id"]),
            metadata_id=str(row["metadata_id"]),
            user_id=str(row["user_id"]),
            original_filename=str(row["original_filename"]),
            storage_reference=str(row["storage_reference"]),
            content_hash_algorithm=(
                str(row["content_hash_algorithm"])
                if row.get("content_hash_algorithm") is not None
                else None
            ),
            content_hash=(
                str(row["content_hash"])
                if row.get("content_hash") is not None
                else None
            ),
            extension=str(row["extension"]),
            size_bytes=int(row["size_bytes"]),
            mime_type=str(row["mime_type"]),
            uploaded_at=row["uploaded_at"],
            draft_position=(
                int(row["draft_position"])
                if row.get("draft_position") is not None else None
            ),
            detached_at=row.get("detached_at"),
            idempotency_key=(
                str(row["idempotency_key"])
                if row.get("idempotency_key") is not None else None
            ),
            request_fingerprint=(
                str(row["request_fingerprint"])
                if row.get("request_fingerprint") is not None else None
            ),
            draft_version=(
                int(row["draft_version"])
                if row.get("draft_version") is not None else None
            ),
        )

    def _submitted_certificate_from_record(
        self,
        row: dict[str, object],
    ) -> SubmittedCertificate:
        return SubmittedCertificate(
            certificate_id=str(row["certificate_id"]),
            metadata_id=str(row["metadata_id"]),
            file_id=str(row["file_id"]),
            user_id=str(row["user_id"]),
            profile_id=str(row["profile_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            category_id=str(row["category_id"]),
            category_nature=CurricularRequirementNature(str(row["category_nature"])),
            subtype=str(row["subtype"]) if row.get("subtype") is not None else None,
            docente_status=CertificateDocenteStatus(str(row["docente_status"])),
            institutional_status=CertificateInstitutionalStatus(
                str(row["institutional_status"])
            ),
            homologated_hours=int(row["homologated_hours"]),
            submitted_at=row["submitted_at"],
            withdrawn_at=row.get("withdrawn_at"),
            final_category_id=(
                str(row["final_category_id"])
                if row.get("final_category_id") is not None else None
            ),
            final_subtype=(
                str(row["final_subtype"])
                if row.get("final_subtype") is not None else None
            ),
            academic_rule_version_id=(
                str(row["academic_rule_version_id"])
                if row.get("academic_rule_version_id") is not None
                else None
            ),
            academic_rule_checksum=(
                str(row["academic_rule_checksum"])
                if row.get("academic_rule_checksum") is not None
                else None
            ),
            academic_calculation_snapshot=row.get("academic_calculation_snapshot"),  # type: ignore[arg-type]
            document_date=row.get("document_date"),  # type: ignore[arg-type]
            deadline_policy_id=(str(row["deadline_policy_id"]) if row.get("deadline_policy_id") is not None else None),
            deadline_policy_version=(int(row["deadline_policy_version"]) if row.get("deadline_policy_version") is not None else None),
            deadline_months=(int(row["deadline_months"]) if row.get("deadline_months") is not None else None),
            deadline_date=row.get("deadline_date"),  # type: ignore[arg-type]
            submitted_outside_deadline=(bool(row["submitted_outside_deadline"]) if row.get("submitted_outside_deadline") is not None else None),
            late_submission_justification=(str(row["late_submission_justification"]) if row.get("late_submission_justification") is not None else None),
            revision_id=(str(row["revision_id"]) if row.get("revision_id") is not None else None),
            revision_number=int(row.get("revision_number") or 1),
            project_condition=(ProjectCondition(str(row["project_condition"])) if row.get("project_condition") is not None else None),
            project_name=(str(row["project_name"]) if row.get("project_name") is not None else None),
            scholarship_condition=(ScholarshipCondition(str(row["scholarship_condition"])) if row.get("scholarship_condition") is not None else None),
        )

    @staticmethod
    def _certificate_revision_from_record(
        row: dict[str, object],
    ) -> CertificateRevision:
        return CertificateRevision(
            revision_id=str(row["revision_id"]),
            certificate_id=str(row["certificate_id"]),
            revision_number=int(row["revision_number"]),
            author_user_id=str(row["author_user_id"]),
            submitted_at=row["submitted_at"],
            file_id=str(row["file_id"]),
            original_filename=str(row["original_filename"]),
            activity_title=str(row["activity_title"]),
            category_id=str(row["category_id"]),
            category_nature=CurricularRequirementNature(str(row["category_nature"])),
            subtype=(str(row["subtype"]) if row.get("subtype") is not None else None),
            declared_hours=int(row["declared_hours"]),
            realization_month=int(row["realization_month"]),
            realization_year=int(row["realization_year"]),
            reference_semester=str(row["reference_semester"]),
            responsible_institution=str(row["responsible_institution"]),
            proof_type=str(row["proof_type"]),
            project_condition=ProjectCondition(str(row["project_condition"])),
            project_name=(str(row["project_name"]) if row.get("project_name") is not None else None),
            scholarship_condition=ScholarshipCondition(str(row["scholarship_condition"])),
            academic_rule_version_id=(str(row["academic_rule_version_id"]) if row.get("academic_rule_version_id") is not None else None),
            academic_rule_checksum=(str(row["academic_rule_checksum"]) if row.get("academic_rule_checksum") is not None else None),
            academic_calculation_snapshot=row.get("academic_calculation_snapshot"),  # type: ignore[arg-type]
            is_current=str(row["revision_id"]) == str(row["current_revision_id"]),
            files=PostgresAcademicRepository._evidence_files_from_record(row),
        )

    @staticmethod
    def _academic_timeline_entry_from_record(
        row: dict[str, object],
    ) -> AcademicTimelineEntry:
        return AcademicTimelineEntry(
            event_id=str(row["event_id"]),
            certificate_id=str(row["certificate_id"]),
            revision_id=str(row["revision_id"]),
            axis=AcademicTimelineAxis(str(row["axis"])),
            previous_state=(str(row["previous_state"]) if row.get("previous_state") is not None else None),
            new_state=str(row["new_state"]),
            author_user_id=str(row["author_user_id"]),
            author_name=(str(row["author_name"]) if row.get("author_name") is not None else None),
            reason=(str(row["reason"]) if row.get("reason") is not None else None),
            occurred_at=row["occurred_at"],
        )

    def _submitted_certificate_summary_from_record(
        self,
        row: dict[str, object],
    ) -> SubmittedCertificateSummary:
        return SubmittedCertificateSummary(
            certificate_id=str(row["certificate_id"]),
            metadata_id=str(row["metadata_id"]),
            file_id=str(row["file_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            category_id=str(row["category_id"]),
            category_nature=CurricularRequirementNature(str(row["category_nature"])),
            subtype=str(row["subtype"]) if row["subtype"] is not None else None,
            activity_title=str(row["activity_title"]),
            declared_hours=int(row["declared_hours"]),
            realization_month=int(row["realization_month"]),
            realization_year=int(row["realization_year"]),
            reference_semester=str(row["reference_semester"]),
            responsible_institution=str(row["responsible_institution"]),
            proof_type=str(row["proof_type"]),
            original_filename=str(row["original_filename"]),
            docente_status=CertificateDocenteStatus(str(row["docente_status"])),
            institutional_status=CertificateInstitutionalStatus(
                str(row["institutional_status"])
            ),
            homologated_hours=int(row["homologated_hours"]),
            submitted_at=row["submitted_at"],
            withdrawn_at=row.get("withdrawn_at"),
            revision_id=(str(row["revision_id"]) if row.get("revision_id") is not None else None),
            revision_number=int(row.get("revision_number") or 1),
            project_condition=(ProjectCondition(str(row["project_condition"])) if row.get("project_condition") is not None else None),
            project_name=(str(row["project_name"]) if row.get("project_name") is not None else None),
            scholarship_condition=(ScholarshipCondition(str(row["scholarship_condition"])) if row.get("scholarship_condition") is not None else None),
            files=self._evidence_files_from_record(row),
        )

    def _validator_certificate_detail_from_record(
        self,
        row: dict[str, object],
        *,
        decision_history: tuple[ValidatorCertificateDecisionHistoryEntry, ...],
    ) -> ValidatorCertificateDetail:
        return ValidatorCertificateDetail(
            certificate_id=str(row["certificate_id"]),
            student_name=str(row["student_name"]),
            student_enrollment=str(row["student_enrollment"]),
            course_name=str(row["course_name"]),
            course_code=str(row["course_code"]),
            grade_name=str(row["grade_name"]),
            category_id=str(row["category_id"]),
            category_nature=CurricularRequirementNature(str(row["category_nature"])),
            subtype=str(row["subtype"]) if row["subtype"] is not None else None,
            activity_title=str(row["activity_title"]),
            declared_hours=int(row["declared_hours"]),
            realization_month=int(row["realization_month"]),
            realization_year=int(row["realization_year"]),
            reference_semester=str(row["reference_semester"]),
            responsible_institution=str(row["responsible_institution"]),
            proof_type=str(row["proof_type"]),
            original_filename=str(row["original_filename"]),
            file_extension=str(row["file_extension"]),
            file_size_bytes=int(row["file_size_bytes"]),
            file_mime_type=str(row["file_mime_type"]),
            file_uploaded_at=row["file_uploaded_at"],
            file_available=False,
            docente_status=CertificateDocenteStatus(str(row["docente_status"])),
            institutional_status=CertificateInstitutionalStatus(
                str(row["institutional_status"])
            ),
            homologated_hours=int(row["homologated_hours"]),
            decision_justification=(
                str(row["decision_justification"])
                if row["decision_justification"] is not None
                else None
            ),
            decision_author_name=(
                str(row["decision_author_name"])
                if row["decision_author_name"] is not None
                else None
            ),
            decided_at=row["decided_at"],
            decision_history=decision_history,
            institutional_forwarding=(
                ValidatorCertificateInstitutionalForwarding(
                    protocol_reference=(
                        str(row["institutional_protocol_reference"])
                        if row["institutional_protocol_reference"] is not None
                        else None
                    ),
                    forwarded_at=row["institutional_forwarded_at"],
                    registered_at=row["institutional_forwarding_registered_at"],
                    responsible_name=(
                        str(row["institutional_forwarding_responsible_name"])
                        if row["institutional_forwarding_responsible_name"] is not None
                        else None
                    ),
                )
                if row["institutional_forwarding_registered_at"] is not None
                else None
            ),
            submitted_at=row["submitted_at"],
            revision_id=(str(row["revision_id"]) if row.get("revision_id") is not None else None),
            revision_number=int(row.get("revision_number") or 1),
            project_condition=(ProjectCondition(str(row["project_condition"])) if row.get("project_condition") is not None else None),
            project_name=(str(row["project_name"]) if row.get("project_name") is not None else None),
            scholarship_condition=(ScholarshipCondition(str(row["scholarship_condition"])) if row.get("scholarship_condition") is not None else None),
            user_id=str(row.get("user_id") or ""),
            course_id=str(row.get("course_id") or ""),
            grade_id=str(row.get("grade_id") or ""),
            proposed_category_id=str(
                row.get("proposed_category_id") or row["category_id"]
            ),
            proposed_subtype=(
                str(row["proposed_subtype"])
                if row.get("proposed_subtype") is not None else None
            ),
            final_category_id=(
                str(row["final_category_id"])
                if row.get("final_category_id") is not None else None
            ),
            final_subtype=(
                str(row["final_subtype"])
                if row.get("final_subtype") is not None else None
            ),
            unit_count=(
                int(row["unit_count"]) if row.get("unit_count") is not None else None
            ),
            potential_hours=(
                int(row["potential_hours"])
                if row.get("potential_hours") is not None else None
            ),
            potential_rule=str(row.get("potential_rule") or ""),
            files=self._evidence_files_from_record(row),
        )

    @staticmethod
    def _evidence_files_from_record(
        row: dict[str, object],
    ) -> tuple[CertificateEvidenceFile, ...]:
        raw_files = row.get("files")
        if not isinstance(raw_files, list):
            return ()
        files: list[CertificateEvidenceFile] = []
        for raw in raw_files:
            if not isinstance(raw, dict):
                continue
            uploaded_at = raw.get("uploaded_at")
            if isinstance(uploaded_at, str):
                uploaded_at = datetime.fromisoformat(uploaded_at)
            if not isinstance(uploaded_at, datetime):
                continue
            files.append(
                CertificateEvidenceFile(
                    file_id=str(raw["file_id"]),
                    position=int(raw["position"]),
                    original_filename=str(raw["original_filename"]),
                    extension=str(raw["extension"]),
                    size_bytes=int(raw["size_bytes"]),
                    mime_type=str(raw["mime_type"]),
                    uploaded_at=uploaded_at,
                )
            )
        return tuple(files)

    @staticmethod
    def _academic_rule_version_from_record(
        row: dict[str, object],
    ) -> AcademicRuleVersion:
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

    def _certificate_decision_history_entry_from_record(
        self,
        row: dict[str, object],
    ) -> ValidatorCertificateDecisionHistoryEntry:
        return ValidatorCertificateDecisionHistoryEntry(
            status_type=str(row["status_type"]),
            previous_value=(
                CertificateDocenteStatus(str(row["previous_value"]))
                if row["previous_value"] is not None
                else None
            ),
            new_value=CertificateDocenteStatus(str(row["new_value"])),
            responsible_name=(
                str(row["responsible_name"])
                if row["responsible_name"] is not None
                else None
            ),
            reason=str(row["reason"]),
            changed_at=row["changed_at"],
            homologated_hours=(
                int(row["homologated_hours"])
                if row["homologated_hours"] is not None
                else None
            ),
            final_category_id=(
                str(row["final_category_id"])
                if row.get("final_category_id") is not None else None
            ),
            final_subtype=(
                str(row["final_subtype"])
                if row.get("final_subtype") is not None else None
            ),
            revision_id=(str(row["revision_id"]) if row.get("revision_id") is not None else None),
        )

    def _validator_queue_certificate_summary_from_record(
        self,
        row: dict[str, object],
    ) -> ValidatorQueueCertificateSummary:
        return ValidatorQueueCertificateSummary(
            certificate_id=str(row["certificate_id"]),
            student_name=str(row["student_name"]),
            student_enrollment=str(row["student_enrollment"]),
            course_name=str(row["course_name"]),
            course_code=str(row["course_code"]),
            grade_name=str(row["grade_name"]),
            category_id=str(row["category_id"]),
            category_nature=CurricularRequirementNature(str(row["category_nature"])),
            subtype=str(row["subtype"]) if row["subtype"] is not None else None,
            activity_title=str(row["activity_title"]),
            declared_hours=int(row["declared_hours"]),
            realization_month=int(row["realization_month"]),
            realization_year=int(row["realization_year"]),
            reference_semester=str(row["reference_semester"]),
            docente_status=CertificateDocenteStatus(str(row["docente_status"])),
            institutional_status=CertificateInstitutionalStatus(
                str(row["institutional_status"])
            ),
            homologated_hours=int(row["homologated_hours"]),
            submitted_at=row["submitted_at"],
            revision_id=(str(row["revision_id"]) if row.get("revision_id") is not None else None),
            revision_number=int(row.get("revision_number") or 1),
        )


def _like_filter(value: str) -> str:
    escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"
