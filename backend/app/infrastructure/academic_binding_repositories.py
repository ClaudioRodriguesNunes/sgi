from __future__ import annotations

from datetime import date, datetime
from uuid import uuid4

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.academic import AcademicStatus, CurriculumGrade
from backend.app.domain.academic_binding import (
    AcademicBinding,
    AcademicBindingStatus,
    CurriculumMigrationRequest,
    CurriculumMigrationStatus,
    EnrollmentDerivationStatus,
)


class PostgresAcademicBindingRepository:
    """Persistence owner for the additive vínculo/migration aggregate."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def get_binding_for_student(self, student_user_id: str) -> AcademicBinding | None:
        return self._get_binding("student_user_id", student_user_id)

    def get_binding(self, binding_id: str) -> AcademicBinding | None:
        return self._get_binding("binding_id", binding_id)

    def derive_enrollment(self, enrollment_raw: str) -> dict[str, object]:
        raw_value = str(enrollment_raw)
        normalized = raw_value.strip().upper().replace(" ", "")
        if len(normalized) == 9 and normalized.isdigit():
            modality = {
                "0": "REMATRICULA",
                "1": "PROCESSO_SELETIVO_1_SEMESTRE",
                "2": "PROCESSO_SELETIVO_2_SEMESTRE",
                "3": "TRANSFERENCIA",
                "4": "REVINCULACAO",
                "5": "ISOLADAS_OU_MOBILIDADE",
                "6": "MUDANCA_DE_CURSO",
                "7": "CONVENIO_CULTURAL",
                "8": "REINGRESSO",
                "9": "MANDADO_JUDICIAL",
            }.get(normalized[0])
            data: dict[str, object] = {
                "layout": "M_AA_CC_OOO_D",
                "modality_raw": normalized[0],
                "modality_known": modality,
                "admission_year_two_digits_raw": normalized[1:3],
                "course_code_raw": normalized[3:5],
                "sequence_raw": normalized[5:8],
                "check_digit_raw": normalized[8],
                "admission_year": None,
                "semester": None,
                "check_digit_valid": None,
                "course_mapping_source": None,
            }
            course_id = self._mapped_course_id(normalized[3:5])
            if course_id is not None:
                data["course_mapping_source"] = "sgi_enrollment_course_code_mappings"
            return {
                "enrollment_raw": raw_value,
                "derivation_status": EnrollmentDerivationStatus.PARTIAL.value,
                "derivation_rule": "UFF_9_DIGITS_KNOWN_LAYOUT_WITH_UNRESOLVED_INSTITUTIONAL_FIELDS_V1",
                "derived_data": data,
                "course_id": course_id,
            }

        return {
            "enrollment_raw": raw_value,
            "derivation_status": EnrollmentDerivationStatus.INDETERMINATE.value,
            "derivation_rule": "RAW_ONLY_NO_KNOWN_INSTITUTIONAL_LAYOUT_V1",
            "derived_data": {
                "layout": None,
                "raw_value_preserved": True,
                "admission_year": None,
                "course_code_raw": None,
                "semester": None,
                "check_digit_valid": None,
            },
            "course_id": None,
        }

    def create_binding(self, binding: AcademicBinding, *, actor_user_id: str) -> AcademicBinding:
        event_type = "SUBMITTED" if binding.state_version == 1 else "UPDATED"
        snapshot = self._binding_snapshot(binding)
        query = """
        INSERT INTO sgi_academic_bindings (
            binding_id, student_user_id, enrollment_raw, status, derivation_status,
            derivation_rule, derived_data, course_id, initial_grade_id, current_grade_id,
            confirmed_by, confirmed_at, rejection_reason, state_version, created_at, updated_at
        ) VALUES (
            %(binding_id)s, %(student_user_id)s, %(enrollment_raw)s, %(status)s,
            %(derivation_status)s, %(derivation_rule)s, %(derived_data)s, %(course_id)s,
            %(initial_grade_id)s, %(current_grade_id)s, %(confirmed_by)s, %(confirmed_at)s,
            %(rejection_reason)s, %(state_version)s, %(created_at)s, %(updated_at)s
        )
        ON CONFLICT (student_user_id) DO UPDATE SET
            enrollment_raw = EXCLUDED.enrollment_raw,
            status = EXCLUDED.status,
            derivation_status = EXCLUDED.derivation_status,
            derivation_rule = EXCLUDED.derivation_rule,
            derived_data = EXCLUDED.derived_data,
            course_id = EXCLUDED.course_id,
            initial_grade_id = EXCLUDED.initial_grade_id,
            current_grade_id = EXCLUDED.current_grade_id,
            confirmed_by = EXCLUDED.confirmed_by,
            confirmed_at = EXCLUDED.confirmed_at,
            rejection_reason = EXCLUDED.rejection_reason,
            state_version = EXCLUDED.state_version,
            updated_at = EXCLUDED.updated_at
        RETURNING *
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, self._binding_params(binding))
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("Vínculo acadêmico não foi persistido.")
                self._insert_binding_event(
                    cursor,
                    binding_id=str(row["binding_id"]),
                    event_type=event_type,
                    status=str(row["status"]),
                    snapshot=snapshot,
                    actor_user_id=actor_user_id,
                    state_version=int(row["state_version"]),
                    occurred_at=row["updated_at"],
                )
            connection.commit()
        return self._binding_from_row(row)

    def decide_binding(
        self,
        binding: AcademicBinding,
        *,
        actor_user_id: str,
        course_id: str | None,
        initial_grade_id: str | None,
        current_grade_id: str | None,
        admission_year: int | None,
        current_period: int | None,
        academic_status: AcademicStatus | None,
        decision_reason: str | None,
    ) -> AcademicBinding:
        now = datetime.now(binding.updated_at.tzinfo)
        status = (
            AcademicBindingStatus.REJECTED
            if decision_reason is not None
            else AcademicBindingStatus.CONFIRMED
        )
        query = """
        UPDATE sgi_academic_bindings
        SET status = %(status)s,
            course_id = %(course_id)s,
            initial_grade_id = %(initial_grade_id)s,
            current_grade_id = %(current_grade_id)s,
            confirmed_by = %(confirmed_by)s,
            confirmed_at = %(confirmed_at)s,
            rejection_reason = %(rejection_reason)s,
            state_version = state_version + 1,
            updated_at = %(updated_at)s
        WHERE binding_id = %(binding_id)s
          AND status = 'PENDING_CONFIRMATION'
          AND state_version = %(expected_version)s
        RETURNING *
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                try:
                    cursor.execute(
                        query,
                        {
                            "binding_id": binding.binding_id,
                            "status": status.value,
                            "course_id": course_id,
                            "initial_grade_id": initial_grade_id,
                            "current_grade_id": current_grade_id,
                            "confirmed_by": actor_user_id if status is AcademicBindingStatus.CONFIRMED else None,
                            "confirmed_at": now if status is AcademicBindingStatus.CONFIRMED else None,
                            "rejection_reason": decision_reason,
                            "updated_at": now,
                            "expected_version": binding.state_version,
                        },
                    )
                except errors.ForeignKeyViolation as exc:
                    connection.rollback()
                    raise ValueError("Curso ou Grade não pertence a uma referência válida.") from exc
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    raise ValueError("Vínculo alterado por outra decisão ou já decidido.")

                if (
                    status is AcademicBindingStatus.CONFIRMED
                    and admission_year is not None
                    and current_period is not None
                    and academic_status is not None
                ):
                    self._upsert_legacy_profile(
                        cursor,
                        user_id=str(row["student_user_id"]),
                        course_id=str(course_id),
                        grade_id=str(initial_grade_id),
                        enrollment=str(row["enrollment_raw"]),
                        admission_year=admission_year,
                        current_period=current_period,
                        academic_status=academic_status.value,
                        now=now,
                    )
                self._insert_binding_event(
                    cursor,
                    binding_id=str(row["binding_id"]),
                    event_type=status.value,
                    status=str(row["status"]),
                    snapshot=self._binding_snapshot(self._binding_from_row(row), reason=decision_reason),
                    actor_user_id=actor_user_id,
                    state_version=int(row["state_version"]),
                    occurred_at=row["updated_at"],
                )
            connection.commit()
        return self._binding_from_row(row)

    def list_pending_bindings(self, course_ids: tuple[str, ...]) -> list[AcademicBinding]:
        if not course_ids:
            return []
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT * FROM sgi_academic_bindings
                WHERE status = 'PENDING_CONFIRMATION'
                  AND (course_id IS NULL OR course_id = ANY(%s))
                ORDER BY updated_at, binding_id
                """,
                (list(course_ids),),
            ).fetchall()
        return [self._binding_from_row(row) for row in rows]

    def create_migration_request(
        self, request: CurriculumMigrationRequest, *, actor_user_id: str
    ) -> CurriculumMigrationRequest:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                today = date.today()
                cursor.execute(
                    """
                    SELECT 1
                    FROM sgi_curriculum_grade_successions
                    WHERE course_id=%s AND source_grade_id=%s AND target_grade_id=%s
                      AND active=TRUE AND state='APPROVED'
                      AND effective_from <= %s
                      AND (effective_to IS NULL OR effective_to >= %s)
                    LIMIT 1
                    """,
                    (
                        request.course_id,
                        request.source_grade_id,
                        request.target_grade_id,
                        today,
                        today,
                    ),
                )
                if cursor.fetchone() is None:
                    connection.rollback()
                    raise ValueError(
                        "Não existe uma nova grade disponível para migração neste momento."
                    )
                cursor.execute(
                    """
                    INSERT INTO sgi_curriculum_migration_requests (
                        request_id, binding_id, student_user_id, course_id,
                        source_grade_id, target_grade_id, state, justification,
                        student_complement, requested_by, requested_at, decided_by,
                        decided_at, decision_justification, state_version, created_at, updated_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,'REQUESTED',%s,NULL,%s,%s,NULL,NULL,NULL,1,%s,%s)
                    ON CONFLICT DO NOTHING
                    RETURNING *
                    """,
                    (
                        request.request_id,
                        request.binding_id,
                        request.student_user_id,
                        request.course_id,
                        request.source_grade_id,
                        request.target_grade_id,
                        request.justification,
                        request.requested_by,
                        request.requested_at,
                        request.created_at,
                        request.updated_at,
                    ),
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    raise ValueError(
                        "Já existe uma solicitação de migração aberta para este vínculo."
                    )
                self._insert_migration_event(
                    cursor, row, "REQUESTED", actor_user_id, row["updated_at"]
                )
            connection.commit()
        return self._migration_from_row(row)

    def get_migration_request(self, request_id: str) -> CurriculumMigrationRequest | None:
        return self._get_migration("request_id", request_id)

    def list_migration_requests(
        self, course_ids: tuple[str, ...]
    ) -> list[CurriculumMigrationRequest]:
        if not course_ids:
            return []
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT * FROM sgi_curriculum_migration_requests
                WHERE course_id = ANY(%s)
                ORDER BY requested_at, request_id
                """,
                (list(course_ids),),
            ).fetchall()
        return [self._migration_from_row(row) for row in rows]

    def list_migrations_for_student(
        self, student_user_id: str
    ) -> list[CurriculumMigrationRequest]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT * FROM sgi_curriculum_migration_requests
                WHERE student_user_id=%s
                ORDER BY requested_at, request_id
                """,
                (student_user_id,),
            ).fetchall()
        return [self._migration_from_row(row) for row in rows]

    def list_eligible_migration_targets(
        self, *, course_id: str, source_grade_id: str
    ) -> list[CurriculumGrade]:
        today = date.today()
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT target_grade.grade_id,
                       target_grade.course_id,
                       target_grade.name,
                       target_grade.active,
                       target_grade.admission_year_start,
                       target_grade.admission_year_end
                FROM sgi_curriculum_grade_successions AS succession
                JOIN sgi_curriculum_grades AS target_grade
                  ON target_grade.grade_id = succession.target_grade_id
                 AND target_grade.course_id = succession.course_id
                WHERE succession.course_id=%s
                  AND succession.source_grade_id=%s
                  AND succession.active=TRUE
                  AND succession.state='APPROVED'
                  AND succession.effective_from <= %s
                  AND (succession.effective_to IS NULL OR succession.effective_to >= %s)
                  AND target_grade.active=TRUE
                  AND target_grade.administrative_status='ACTIVE'
                ORDER BY target_grade.name, target_grade.grade_id
                """,
                (course_id, source_grade_id, today, today),
            ).fetchall()
        return [
            CurriculumGrade(
                grade_id=str(row["grade_id"]),
                course_id=str(row["course_id"]),
                name=str(row["name"]),
                active=bool(row["active"]),
                admission_year_start=(
                    int(row["admission_year_start"])
                    if row["admission_year_start"] is not None else None
                ),
                admission_year_end=(
                    int(row["admission_year_end"])
                    if row["admission_year_end"] is not None else None
                ),
            )
            for row in rows
        ]

    def complement_migration_request(
        self, request: CurriculumMigrationRequest, *, complement: str, actor_user_id: str
    ) -> CurriculumMigrationRequest:
        now = datetime.now(request.updated_at.tzinfo)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_curriculum_migration_requests
                    SET state='REQUESTED', student_complement=%s,
                        state_version=state_version+1, updated_at=%s
                    WHERE request_id=%s AND state='NEEDS_INFORMATION'
                      AND state_version=%s
                    RETURNING *
                    """,
                    (complement, now, request.request_id, request.state_version),
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    raise ValueError("Solicitação não está aguardando complemento.")
                self._insert_migration_event(
                    cursor, row, "COMPLEMENTED", actor_user_id, now
                )
            connection.commit()
        return self._migration_from_row(row)

    def cancel_migration_request(
        self, request: CurriculumMigrationRequest, *, actor_user_id: str
    ) -> CurriculumMigrationRequest:
        now = datetime.now(request.updated_at.tzinfo)
        return self._transition_migration(
            request,
            actor_user_id=actor_user_id,
            state=CurriculumMigrationStatus.CANCELLED,
            justification="Cancelada pelo Aluno.",
            now=now,
        )

    def decide_migration_request(
        self,
        request: CurriculumMigrationRequest,
        *,
        actor_user_id: str,
        state: CurriculumMigrationStatus,
        decision_justification: str,
    ) -> CurriculumMigrationRequest:
        now = datetime.now(request.updated_at.tzinfo)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT * FROM sgi_curriculum_migration_requests
                    WHERE request_id=%s FOR UPDATE
                    """,
                    (request.request_id,),
                )
                current = cursor.fetchone()
                if current is None or int(current["state_version"]) != request.state_version:
                    connection.rollback()
                    raise ValueError("Solicitação alterada por outra decisão.")
                if state is CurriculumMigrationStatus.APPROVED:
                    cursor.execute(
                        """
                        SELECT 1
                        FROM sgi_curriculum_grade_successions AS succession
                        JOIN sgi_curriculum_grades AS target_grade
                          ON target_grade.course_id = succession.course_id
                         AND target_grade.grade_id = succession.target_grade_id
                        WHERE succession.course_id=%s
                          AND succession.source_grade_id=%s
                          AND succession.target_grade_id=%s
                          AND succession.active=TRUE
                          AND succession.state='APPROVED'
                          AND succession.effective_from <= CURRENT_DATE
                          AND (succession.effective_to IS NULL OR succession.effective_to >= CURRENT_DATE)
                          AND target_grade.active=TRUE
                          AND target_grade.administrative_status='ACTIVE'
                        LIMIT 1
                        """,
                        (
                            current["course_id"],
                            current["source_grade_id"],
                            current["target_grade_id"],
                        ),
                    )
                    if cursor.fetchone() is None:
                        connection.rollback()
                        raise ValueError(
                            "Sucessão institucional explícita não encontrada para a migração."
                        )
                    cursor.execute(
                        """
                        SELECT * FROM sgi_academic_bindings
                        WHERE binding_id=%s AND status='CONFIRMED'
                        FOR UPDATE
                        """,
                        (current["binding_id"],),
                    )
                    binding = cursor.fetchone()
                    if binding is None or binding["current_grade_id"] != current["source_grade_id"]:
                        connection.rollback()
                        raise ValueError("A Grade atual do vínculo não corresponde à origem da migração.")
                    cursor.execute(
                        """
                        UPDATE sgi_academic_bindings
                        SET current_grade_id=%s, state_version=state_version+1, updated_at=%s
                        WHERE binding_id=%s
                        RETURNING *
                        """,
                        (current["target_grade_id"], now, current["binding_id"]),
                    )
                    updated_binding = cursor.fetchone()
                    self._insert_binding_event(
                        cursor,
                        binding_id=str(updated_binding["binding_id"]),
                        event_type="UPDATED",
                        status=str(updated_binding["status"]),
                        snapshot=self._binding_snapshot(
                            self._binding_from_row(updated_binding),
                            previous_grade_id=str(binding["current_grade_id"]),
                            migration_request_id=request.request_id,
                        ),
                        actor_user_id=actor_user_id,
                        state_version=int(updated_binding["state_version"]),
                        occurred_at=now,
                    )
                    self._update_legacy_profile_grade(
                        cursor,
                        user_id=str(current["student_user_id"]),
                        course_id=str(current["course_id"]),
                        grade_id=str(current["target_grade_id"]),
                        now=now,
                    )
                cursor.execute(
                    """
                    UPDATE sgi_curriculum_migration_requests
                    SET state=%s, decided_by=%s, decided_at=%s,
                        decision_justification=%s, state_version=state_version+1,
                        updated_at=%s
                    WHERE request_id=%s
                    RETURNING *
                    """,
                    (
                        state.value,
                        actor_user_id,
                        now,
                        decision_justification,
                        now,
                        request.request_id,
                    ),
                )
                row = cursor.fetchone()
                self._insert_migration_event(cursor, row, state.value, actor_user_id, now)
            connection.commit()
        return self._migration_from_row(row)

    def _transition_migration(
        self,
        request: CurriculumMigrationRequest,
        *,
        actor_user_id: str,
        state: CurriculumMigrationStatus,
        justification: str,
        now: datetime,
    ) -> CurriculumMigrationRequest:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_curriculum_migration_requests
                    SET state=%s, decided_by=%s, decided_at=%s,
                        decision_justification=%s, state_version=state_version+1,
                        updated_at=%s
                    WHERE request_id=%s AND state_version=%s
                      AND state IN ('REQUESTED','NEEDS_INFORMATION')
                    RETURNING *
                    """,
                    (
                        state.value,
                        actor_user_id,
                        now,
                        justification,
                        now,
                        request.request_id,
                        request.state_version,
                    ),
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    raise ValueError("Solicitação não pode mais ser cancelada.")
                self._insert_migration_event(cursor, row, state.value, actor_user_id, now)
            connection.commit()
        return self._migration_from_row(row)

    def _get_binding(self, field: str, value: str) -> AcademicBinding | None:
        if field not in {"binding_id", "student_user_id"}:
            raise ValueError("Campo de vínculo inválido.")
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                f"SELECT * FROM sgi_academic_bindings WHERE {field}=%s", (value,)
            ).fetchone()
        return None if row is None else self._binding_from_row(row)

    def _get_migration(self, field: str, value: str) -> CurriculumMigrationRequest | None:
        if field != "request_id":
            raise ValueError("Campo de migração inválido.")
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT * FROM sgi_curriculum_migration_requests WHERE request_id=%s",
                (value,),
            ).fetchone()
        return None if row is None else self._migration_from_row(row)

    def _mapped_course_id(self, course_code: str) -> str | None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT course_id FROM sgi_enrollment_course_code_mappings
                WHERE enrollment_course_code=%s AND effective_from <= CURRENT_DATE
                  AND (effective_to IS NULL OR effective_to >= CURRENT_DATE)
                ORDER BY effective_from DESC, mapping_id
                LIMIT 1
                """,
                (course_code,),
            ).fetchone()
        return None if row is None else str(row["course_id"])

    def _upsert_legacy_profile(
        self,
        cursor: psycopg.Cursor[dict[str, object]],
        *,
        user_id: str,
        course_id: str,
        grade_id: str,
        enrollment: str,
        admission_year: int,
        current_period: int,
        academic_status: str,
        now: datetime,
    ) -> None:
        cursor.execute(
            "SELECT profile_id, created_at FROM sgi_academic_profiles WHERE user_id=%s",
            (user_id,),
        )
        existing = cursor.fetchone()
        cursor.execute(
            """
            INSERT INTO sgi_academic_profiles (
                profile_id,user_id,course_id,grade_id,enrollment,current_period,
                academic_status,admission_year,created_at,updated_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (user_id) DO UPDATE SET
                course_id=EXCLUDED.course_id, grade_id=EXCLUDED.grade_id,
                enrollment=EXCLUDED.enrollment, current_period=EXCLUDED.current_period,
                academic_status=EXCLUDED.academic_status, admission_year=EXCLUDED.admission_year,
                updated_at=EXCLUDED.updated_at
            """,
            (
                str(existing["profile_id"]) if existing else str(uuid4()),
                user_id,
                course_id,
                grade_id,
                enrollment,
                current_period,
                academic_status,
                admission_year,
                existing["created_at"] if existing else now,
                now,
            ),
        )

    def _update_legacy_profile_grade(
        self,
        cursor: psycopg.Cursor[dict[str, object]],
        *,
        user_id: str,
        course_id: str,
        grade_id: str,
        now: datetime,
    ) -> None:
        cursor.execute(
            """
            UPDATE sgi_academic_profiles
            SET course_id=%s, grade_id=%s, updated_at=%s
            WHERE user_id=%s
            """,
            (course_id, grade_id, now, user_id),
        )

    @staticmethod
    def _binding_params(binding: AcademicBinding) -> dict[str, object]:
        return {
            "binding_id": binding.binding_id,
            "student_user_id": binding.student_user_id,
            "enrollment_raw": binding.enrollment_raw,
            "status": binding.status.value,
            "derivation_status": binding.derivation_status.value,
            "derivation_rule": binding.derivation_rule,
            "derived_data": Jsonb(binding.derived_data),
            "course_id": binding.course_id,
            "initial_grade_id": binding.initial_grade_id,
            "current_grade_id": binding.current_grade_id,
            "confirmed_by": binding.confirmed_by,
            "confirmed_at": binding.confirmed_at,
            "rejection_reason": binding.rejection_reason,
            "state_version": binding.state_version,
            "created_at": binding.created_at,
            "updated_at": binding.updated_at,
        }

    @staticmethod
    def _binding_snapshot(
        binding: AcademicBinding, **extra: object
    ) -> dict[str, object]:
        return {
            "binding_id": binding.binding_id,
            "student_user_id": binding.student_user_id,
            "enrollment_raw": binding.enrollment_raw,
            "status": binding.status.value,
            "derivation_status": binding.derivation_status.value,
            "derivation_rule": binding.derivation_rule,
            "derived_data": binding.derived_data,
            "course_id": binding.course_id,
            "initial_grade_id": binding.initial_grade_id,
            "current_grade_id": binding.current_grade_id,
            "confirmed_by": binding.confirmed_by,
            "confirmed_at": binding.confirmed_at.isoformat() if binding.confirmed_at else None,
            **extra,
        }

    @staticmethod
    def _insert_binding_event(
        cursor: psycopg.Cursor[dict[str, object]],
        *,
        binding_id: str,
        event_type: str,
        status: str,
        snapshot: dict[str, object],
        actor_user_id: str,
        state_version: int,
        occurred_at: datetime,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO sgi_academic_binding_events (
                event_id,binding_id,event_type,status,snapshot,actor_user_id,state_version,occurred_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                str(uuid4()), binding_id, event_type, status, Jsonb(snapshot),
                actor_user_id, state_version, occurred_at,
            ),
        )

    @staticmethod
    def _insert_migration_event(
        cursor: psycopg.Cursor[dict[str, object]],
        row: dict[str, object],
        event_type: str,
        actor_user_id: str,
        occurred_at: datetime,
    ) -> None:
        snapshot = {
            "request_id": str(row["request_id"]),
            "binding_id": str(row["binding_id"]),
            "student_user_id": str(row["student_user_id"]),
            "course_id": str(row["course_id"]),
            "source_grade_id": str(row["source_grade_id"]),
            "target_grade_id": str(row["target_grade_id"]),
            "state": str(row["state"]),
            "justification": str(row["justification"]),
            "student_complement": row["student_complement"],
            "decision_justification": row["decision_justification"],
        }
        cursor.execute(
            """
            INSERT INTO sgi_curriculum_migration_events (
                event_id,request_id,event_type,state,snapshot,actor_user_id,state_version,occurred_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                str(uuid4()), str(row["request_id"]), event_type, str(row["state"]),
                Jsonb(snapshot), actor_user_id, int(row["state_version"]), occurred_at,
            ),
        )

    @staticmethod
    def _binding_from_row(row: dict[str, object]) -> AcademicBinding:
        return AcademicBinding(
            binding_id=str(row["binding_id"]),
            student_user_id=str(row["student_user_id"]),
            enrollment_raw=str(row["enrollment_raw"]),
            status=AcademicBindingStatus(str(row["status"])),
            derivation_status=EnrollmentDerivationStatus(str(row["derivation_status"])),
            derivation_rule=str(row["derivation_rule"]),
            derived_data=dict(row["derived_data"]),
            course_id=str(row["course_id"]) if row["course_id"] is not None else None,
            initial_grade_id=str(row["initial_grade_id"]) if row["initial_grade_id"] is not None else None,
            current_grade_id=str(row["current_grade_id"]) if row["current_grade_id"] is not None else None,
            confirmed_by=str(row["confirmed_by"]) if row["confirmed_by"] is not None else None,
            confirmed_at=row["confirmed_at"],
            rejection_reason=str(row["rejection_reason"]) if row["rejection_reason"] is not None else None,
            state_version=int(row["state_version"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _migration_from_row(row: dict[str, object]) -> CurriculumMigrationRequest:
        return CurriculumMigrationRequest(
            request_id=str(row["request_id"]),
            binding_id=str(row["binding_id"]),
            student_user_id=str(row["student_user_id"]),
            course_id=str(row["course_id"]),
            source_grade_id=str(row["source_grade_id"]),
            target_grade_id=str(row["target_grade_id"]),
            state=CurriculumMigrationStatus(str(row["state"])),
            justification=str(row["justification"]),
            student_complement=(str(row["student_complement"]) if row["student_complement"] is not None else None),
            requested_by=str(row["requested_by"]),
            requested_at=row["requested_at"],
            decided_by=(str(row["decided_by"]) if row["decided_by"] is not None else None),
            decided_at=row["decided_at"],
            decision_justification=(
                str(row["decision_justification"])
                if row["decision_justification"] is not None
                else None
            ),
            state_version=int(row["state_version"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
