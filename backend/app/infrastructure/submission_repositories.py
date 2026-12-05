from __future__ import annotations

from datetime import UTC, datetime
from typing import Iterable
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.submissions import (
    AcademicSubmission,
    AcademicSubmissionStatus,
    SubmissionDecisionSnapshot,
    SubmissionComplementRequest,
    SubmissionEvidence,
    SubmissionTimelineEntry,
)


class PostgresSubmissionRepository:
    """Persistence owner for the additive PO-004 submission aggregate."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def create(self, submission: AcademicSubmission) -> AcademicSubmission:
        now = submission.created_at
        event_id = str(uuid4())
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_academic_submissions (
                        submission_id, student_user_id, binding_id, course_id, grade_id,
                        activity_id, activity_version_id, form_data, observations, status,
                        state_version, created_at, updated_at, submitted_at, decided_at,
                        recognized_hours, decision_reason
                    ) VALUES (
                        %(submission_id)s, %(student_user_id)s, %(binding_id)s, %(course_id)s,
                        %(grade_id)s, %(activity_id)s, %(activity_version_id)s,
                        %(form_data)s, %(observations)s, 'DRAFT', 1, %(now)s, %(now)s,
                        NULL, NULL, 0, NULL
                    )
                    RETURNING *
                    """,
                    {
                        "submission_id": submission.submission_id,
                        "student_user_id": submission.student_user_id,
                        "binding_id": submission.binding_id,
                        "course_id": submission.course_id,
                        "grade_id": submission.grade_id,
                        "activity_id": submission.activity_id,
                        "activity_version_id": submission.activity_version_id,
                        "form_data": Jsonb(submission.form_data),
                        "observations": submission.observations,
                        "now": now,
                    },
                )
                row = cursor.fetchone()
                assert row is not None
                self._insert_event(
                    cursor,
                    event_id=event_id,
                    submission_id=submission.submission_id,
                    event_type="CREATED",
                    previous_status=None,
                    new_status=AcademicSubmissionStatus.DRAFT,
                    actor_user_id=submission.student_user_id,
                    reason=None,
                    state_version=1,
                    occurred_at=now,
                )
            connection.commit()
        return self._submission(row)

    def get(self, submission_id: str, *, student_user_id: str | None = None) -> AcademicSubmission | None:
        query = "SELECT * FROM sgi_academic_submissions WHERE submission_id = %(submission_id)s"
        values: dict[str, object] = {"submission_id": submission_id}
        if student_user_id is not None:
            query += " AND student_user_id = %(student_user_id)s"
            values["student_user_id"] = student_user_id
        query += " LIMIT 1"
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, values)
                row = cursor.fetchone()
        return self._submission(row) if row else None

    def list_for_student(self, student_user_id: str) -> list[AcademicSubmission]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT * FROM sgi_academic_submissions
                    WHERE student_user_id = %(student_user_id)s
                    ORDER BY created_at DESC, submission_id DESC
                    """,
                    {"student_user_id": student_user_id},
                )
                rows = cursor.fetchall()
        return [self._submission(row) for row in rows]

    def list_for_validator(
        self,
        course_ids: tuple[str, ...],
        *,
        statuses: tuple[AcademicSubmissionStatus, ...] | None = None,
    ) -> list[AcademicSubmission]:
        if not course_ids:
            return []
        query = """
            SELECT * FROM sgi_academic_submissions
            WHERE course_id = ANY(%(course_ids)s)
        """
        values: dict[str, object] = {"course_ids": list(course_ids)}
        if statuses:
            query += " AND status = ANY(%(statuses)s)"
            values["statuses"] = [status.value for status in statuses]
        query += " ORDER BY created_at ASC, submission_id ASC"
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, values)
                rows = cursor.fetchall()
        return [self._submission(row) for row in rows]

    def update_draft(
        self,
        submission_id: str,
        *,
        student_user_id: str,
        expected_version: int,
        form_data: dict[str, object],
        observations: str | None,
        actor_user_id: str,
    ) -> AcademicSubmission | None:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_academic_submissions
                    SET form_data=%(form_data)s, observations=%(observations)s,
                        state_version=state_version + 1, updated_at=%(now)s
                    WHERE submission_id=%(submission_id)s
                      AND student_user_id=%(student_user_id)s
                      AND status='DRAFT' AND state_version=%(expected_version)s
                    RETURNING *
                    """,
                    {
                        "form_data": Jsonb(form_data),
                        "observations": observations,
                        "now": now,
                        "submission_id": submission_id,
                        "student_user_id": student_user_id,
                        "expected_version": expected_version,
                    },
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    return None
                self._insert_event(
                    cursor,
                    event_id=str(uuid4()),
                    submission_id=submission_id,
                    event_type="UPDATED",
                    previous_status=AcademicSubmissionStatus.DRAFT,
                    new_status=AcademicSubmissionStatus.DRAFT,
                    actor_user_id=actor_user_id,
                    reason=None,
                    state_version=int(row["state_version"]),
                    occurred_at=now,
                )
            connection.commit()
        return self._submission(row)

    def add_evidence(
        self, evidence: SubmissionEvidence, *, actor_user_id: str
    ) -> SubmissionEvidence:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT status
                    FROM sgi_academic_submissions
                    WHERE submission_id = %(submission_id)s
                    FOR UPDATE
                    """,
                    {"submission_id": evidence.submission_id},
                )
                state = cursor.fetchone()
                if state is None:
                    raise KeyError(evidence.submission_id)
                if state["status"] in {
                    AcademicSubmissionStatus.APPROVED.value,
                    AcademicSubmissionStatus.REJECTED.value,
                    AcademicSubmissionStatus.CANCELLED.value,
                }:
                    raise ValueError("A Submissão não aceita novo comprovante neste estado.")
                cursor.execute(
                    """
                    SELECT COALESCE(MAX(position), 0) AS max_position
                    FROM sgi_academic_submission_evidence
                    WHERE submission_id = %s
                    """,
                    (evidence.submission_id,),
                )
                max_position = cursor.fetchone()
                position = int(max_position["max_position"]) + 1
                cursor.execute(
                    """
                    INSERT INTO sgi_academic_submission_evidence (
                        evidence_id, submission_id, position, original_filename,
                        storage_reference, content_hash_algorithm, content_hash,
                        extension, size_bytes, mime_type, uploaded_at, uploaded_by,
                        complement_request_id, replaces_evidence_id
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,NULL)
                    RETURNING *
                    """,
                    (
                        evidence.evidence_id,
                        evidence.submission_id,
                        position,
                        evidence.original_filename,
                        evidence.storage_reference,
                        evidence.content_hash_algorithm,
                        evidence.content_hash,
                        evidence.extension,
                        evidence.size_bytes,
                        evidence.mime_type,
                        evidence.uploaded_at,
                        actor_user_id,
                    ),
                )
                row = cursor.fetchone()
            connection.commit()
        assert row is not None
        return self._evidence(row)

    def list_evidence(self, submission_id: str) -> list[SubmissionEvidence]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT * FROM sgi_academic_submission_evidence
                    WHERE submission_id=%s ORDER BY position
                    """,
                    (submission_id,),
                )
                rows = cursor.fetchall()
        return [self._evidence(row) for row in rows]

    def request_complement(
        self,
        submission_id: str,
        *,
        actor_user_id: str,
        requested_form_fields: tuple[str, ...],
        request_evidence: bool,
        request_observations: bool,
        instruction: str,
    ) -> tuple[AcademicSubmission, SubmissionComplementRequest] | None:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM sgi_academic_submissions WHERE submission_id=%s FOR UPDATE",
                    (submission_id,),
                )
                current = cursor.fetchone()
                if current is None or current["status"] != AcademicSubmissionStatus.UNDER_REVIEW.value:
                    connection.rollback()
                    return None
                cursor.execute(
                    """
                    SELECT 1
                    FROM sgi_academic_submission_complement_requests AS request_row
                    LEFT JOIN sgi_academic_submission_complement_responses AS response_row
                      ON response_row.request_id = request_row.request_id
                    WHERE request_row.submission_id=%s AND response_row.response_id IS NULL
                    LIMIT 1
                    """,
                    (submission_id,),
                )
                if cursor.fetchone() is not None:
                    connection.rollback()
                    return None
                cursor.execute(
                    """
                    SELECT COALESCE(MAX(round_number), 0) + 1 AS next_round
                    FROM sgi_academic_submission_complement_requests
                    WHERE submission_id=%s
                    """,
                    (submission_id,),
                )
                round_number = int(cursor.fetchone()["next_round"])
                next_version = int(current["state_version"]) + 1
                cursor.execute(
                    """
                    UPDATE sgi_academic_submissions
                    SET status='NEEDS_INFORMATION', state_version=%s, updated_at=%s,
                        decision_reason=%s
                    WHERE submission_id=%s
                    RETURNING *
                    """,
                    (next_version, now, instruction, submission_id),
                )
                row = cursor.fetchone()
                request_id = str(uuid4())
                cursor.execute(
                    """
                    INSERT INTO sgi_academic_submission_complement_requests (
                        request_id, submission_id, requested_by, requested_at,
                        requested_form_fields, request_evidence, request_observations,
                        instruction, round_number
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    RETURNING *
                    """,
                    (
                        request_id,
                        submission_id,
                        actor_user_id,
                        now,
                        Jsonb(list(requested_form_fields)),
                        request_evidence,
                        request_observations,
                        instruction,
                        round_number,
                    ),
                )
                request_row = cursor.fetchone()
                self._insert_event(
                    cursor,
                    event_id=str(uuid4()),
                    submission_id=submission_id,
                    event_type="NEEDS_INFORMATION",
                    previous_status=AcademicSubmissionStatus.UNDER_REVIEW,
                    new_status=AcademicSubmissionStatus.NEEDS_INFORMATION,
                    actor_user_id=actor_user_id,
                    reason=instruction,
                    state_version=next_version,
                    occurred_at=now,
                )
            connection.commit()
        assert row is not None and request_row is not None
        return self._submission(row), self._complement_request(request_row)

    def list_complement_requests(self, submission_id: str) -> list[SubmissionComplementRequest]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT request_row.*, response_row.response_id, response_row.responded_at,
                           response_row.previous_form_data, response_row.response_form_data,
                           response_row.previous_observations, response_row.response_observations,
                           response_row.result_observations, response_row.response_evidence_id
                    FROM sgi_academic_submission_complement_requests AS request_row
                    LEFT JOIN sgi_academic_submission_complement_responses AS response_row
                      ON response_row.request_id = request_row.request_id
                    WHERE request_row.submission_id=%s
                    ORDER BY request_row.round_number
                    """,
                    (submission_id,),
                )
                rows = cursor.fetchall()
        return [self._complement_request(row) for row in rows]

    def respond_complement(
        self,
        submission_id: str,
        *,
        student_user_id: str,
        request_id: str,
        form_data: dict[str, object],
        previous_form_data: dict[str, object],
        response_observations: str | None,
        previous_observations: str | None,
        result_observations: str | None,
        evidence: SubmissionEvidence | None,
    ) -> AcademicSubmission | None:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM sgi_academic_submissions WHERE submission_id=%s FOR UPDATE",
                    (submission_id,),
                )
                current = cursor.fetchone()
                if current is None or current["student_user_id"] != student_user_id or current["status"] != AcademicSubmissionStatus.NEEDS_INFORMATION.value:
                    connection.rollback()
                    return None
                cursor.execute(
                    """
                    SELECT request_row.*
                    FROM sgi_academic_submission_complement_requests AS request_row
                    LEFT JOIN sgi_academic_submission_complement_responses AS response_row
                      ON response_row.request_id = request_row.request_id
                    WHERE request_row.request_id=%s AND request_row.submission_id=%s
                      AND response_row.response_id IS NULL
                    FOR UPDATE OF request_row
                    """,
                    (request_id, submission_id),
                )
                request_row = cursor.fetchone()
                if request_row is None:
                    connection.rollback()
                    return None
                response_evidence_id = None
                if evidence is not None:
                    cursor.execute(
                        "SELECT COALESCE(MAX(position), 0) AS max_position FROM sgi_academic_submission_evidence WHERE submission_id=%s",
                        (submission_id,),
                    )
                    position = int(cursor.fetchone()["max_position"]) + 1
                    cursor.execute(
                        """
                        INSERT INTO sgi_academic_submission_evidence (
                            evidence_id, submission_id, position, original_filename,
                            storage_reference, content_hash_algorithm, content_hash,
                            extension, size_bytes, mime_type, uploaded_at, uploaded_by,
                            complement_request_id, replaces_evidence_id
                        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            evidence.evidence_id,
                            submission_id,
                            position,
                            evidence.original_filename,
                            evidence.storage_reference,
                            evidence.content_hash_algorithm,
                            evidence.content_hash,
                            evidence.extension,
                            evidence.size_bytes,
                            evidence.mime_type,
                            evidence.uploaded_at,
                            student_user_id,
                            request_id,
                            evidence.replaces_evidence_id,
                        ),
                    )
                    response_evidence_id = evidence.evidence_id
                next_version = int(current["state_version"]) + 1
                cursor.execute(
                    """
                    UPDATE sgi_academic_submissions
                    SET form_data=%s, observations=%s, status='UNDER_REVIEW',
                        state_version=%s, updated_at=%s, decision_reason=NULL
                    WHERE submission_id=%s RETURNING *
                    """,
                    (Jsonb(form_data), result_observations, next_version, now, submission_id),
                )
                row = cursor.fetchone()
                response_id = str(uuid4())
                cursor.execute(
                    """
                    INSERT INTO sgi_academic_submission_complement_responses (
                        response_id, request_id, submission_id, responded_by, responded_at,
                        previous_form_data, response_form_data, previous_observations,
                        response_observations, result_observations, response_evidence_id
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        response_id,
                        request_id,
                        submission_id,
                        student_user_id,
                        now,
                        Jsonb(previous_form_data),
                        Jsonb(form_data),
                        previous_observations,
                        response_observations,
                        result_observations,
                        response_evidence_id,
                    ),
                )
                self._insert_event(
                    cursor,
                    event_id=str(uuid4()),
                    submission_id=submission_id,
                    event_type="COMPLEMENTED",
                    previous_status=AcademicSubmissionStatus.NEEDS_INFORMATION,
                    new_status=AcademicSubmissionStatus.UNDER_REVIEW,
                    actor_user_id=student_user_id,
                    reason=f"COMPLEMENT_REQUEST:{request_id}",
                    state_version=next_version,
                    occurred_at=now,
                )
            connection.commit()
        assert row is not None
        return self._submission(row)

    def transition(
        self,
        submission_id: str,
        *,
        actor_user_id: str,
        from_statuses: Iterable[AcademicSubmissionStatus],
        target_status: AcademicSubmissionStatus,
        reason: str | None = None,
        expected_version: int | None = None,
    ) -> AcademicSubmission | None:
        now = datetime.now(UTC)
        allowed = [status.value for status in from_statuses]
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM sgi_academic_submissions WHERE submission_id=%s FOR UPDATE",
                    (submission_id,),
                )
                current = cursor.fetchone()
                if current is None or current["status"] not in allowed:
                    connection.rollback()
                    return None
                if expected_version is not None and int(current["state_version"]) != expected_version:
                    connection.rollback()
                    return None
                next_version = int(current["state_version"]) + 1
                submitted_at = current["submitted_at"]
                if target_status is AcademicSubmissionStatus.SUBMITTED and submitted_at is None:
                    submitted_at = now
                decided_at = current["decided_at"]
                cursor.execute(
                    """
                    UPDATE sgi_academic_submissions
                    SET status=%s, state_version=%s, updated_at=%s, submitted_at=%s,
                        decided_at=%s, decision_reason=%s
                    WHERE submission_id=%s
                    RETURNING *
                    """,
                    (
                        target_status.value,
                        next_version,
                        now,
                        submitted_at,
                        decided_at,
                        reason,
                        submission_id,
                    ),
                )
                row = cursor.fetchone()
                self._insert_event(
                    cursor,
                    event_id=str(uuid4()),
                    submission_id=submission_id,
                    event_type=self._event_type(target_status),
                    previous_status=AcademicSubmissionStatus(str(current["status"])),
                    new_status=target_status,
                    actor_user_id=actor_user_id,
                    reason=reason,
                    state_version=next_version,
                    occurred_at=now,
                )
            connection.commit()
        return self._submission(row)

    def complement(
        self,
        submission_id: str,
        *,
        student_user_id: str,
        form_data: dict[str, object],
        observations: str | None,
    ) -> AcademicSubmission | None:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM sgi_academic_submissions WHERE submission_id=%s FOR UPDATE",
                    (submission_id,),
                )
                current = cursor.fetchone()
                if current is None or current["student_user_id"] != student_user_id or current["status"] != AcademicSubmissionStatus.NEEDS_INFORMATION.value:
                    connection.rollback()
                    return None
                next_version = int(current["state_version"]) + 1
                cursor.execute(
                    """
                    UPDATE sgi_academic_submissions
                    SET form_data=%s, observations=%s, status='UNDER_REVIEW',
                        state_version=%s, updated_at=%s, decision_reason=NULL
                    WHERE submission_id=%s RETURNING *
                    """,
                    (Jsonb(form_data), observations, next_version, now, submission_id),
                )
                row = cursor.fetchone()
                self._insert_event(
                    cursor,
                    event_id=str(uuid4()),
                    submission_id=submission_id,
                    event_type="COMPLEMENTED",
                    previous_status=AcademicSubmissionStatus.NEEDS_INFORMATION,
                    new_status=AcademicSubmissionStatus.UNDER_REVIEW,
                    actor_user_id=student_user_id,
                    reason=None,
                    state_version=next_version,
                    occurred_at=now,
                )
            connection.commit()
        return self._submission(row)

    def decide(
        self,
        submission_id: str,
        *,
        actor_user_id: str,
        outcome: AcademicSubmissionStatus,
        recognized_hours: int,
        reason: str,
        snapshot: dict[str, object],
    ) -> tuple[AcademicSubmission, SubmissionDecisionSnapshot] | None:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM sgi_academic_submissions WHERE submission_id=%s FOR UPDATE",
                    (submission_id,),
                )
                current = cursor.fetchone()
                if current is None or current["status"] not in {
                    AcademicSubmissionStatus.SUBMITTED.value,
                    AcademicSubmissionStatus.UNDER_REVIEW.value,
                }:
                    connection.rollback()
                    return None
                next_version = int(current["state_version"]) + 1
                event_id = str(uuid4())
                cursor.execute(
                    """
                    UPDATE sgi_academic_submissions
                    SET status=%s, state_version=%s, updated_at=%s, decided_at=%s,
                        recognized_hours=%s, decision_reason=%s
                    WHERE submission_id=%s RETURNING *
                    """,
                    (
                        outcome.value,
                        next_version,
                        now,
                        now,
                        recognized_hours,
                        reason,
                        submission_id,
                    ),
                )
                row = cursor.fetchone()
                self._insert_event(
                    cursor,
                    event_id=event_id,
                    submission_id=submission_id,
                    event_type="DECISION",
                    previous_status=AcademicSubmissionStatus(str(current["status"])),
                    new_status=outcome,
                    actor_user_id=actor_user_id,
                    reason=reason,
                    state_version=next_version,
                    occurred_at=now,
                )
                snapshot_id = str(uuid4())
                cursor.execute(
                    """
                    INSERT INTO sgi_academic_submission_decision_snapshots (
                        snapshot_id, submission_id, event_id, outcome, recognized_hours,
                        snapshot, decided_by, decided_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    RETURNING *
                    """,
                    (
                        snapshot_id,
                        submission_id,
                        event_id,
                        outcome.value,
                        recognized_hours,
                        Jsonb(snapshot),
                        actor_user_id,
                        now,
                    ),
                )
                snapshot_row = cursor.fetchone()
            connection.commit()
        assert row is not None and snapshot_row is not None
        return self._submission(row), self._snapshot(snapshot_row)

    def list_timeline(self, submission_id: str) -> list[SubmissionTimelineEntry]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT * FROM sgi_academic_submission_events
                    WHERE submission_id=%s ORDER BY occurred_at, event_id
                    """,
                    (submission_id,),
                )
                rows = cursor.fetchall()
        return [self._timeline(row) for row in rows]

    def list_snapshots(self, submission_id: str) -> list[SubmissionDecisionSnapshot]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT * FROM sgi_academic_submission_decision_snapshots
                    WHERE submission_id=%s ORDER BY decided_at, snapshot_id
                    """,
                    (submission_id,),
                )
                rows = cursor.fetchall()
        return [self._snapshot(row) for row in rows]

    @staticmethod
    def _insert_event(
        cursor,
        *,
        event_id: str,
        submission_id: str,
        event_type: str,
        previous_status: AcademicSubmissionStatus | None,
        new_status: AcademicSubmissionStatus,
        actor_user_id: str,
        reason: str | None,
        state_version: int,
        occurred_at: datetime,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO sgi_academic_submission_events (
                event_id, submission_id, event_type, previous_status, new_status,
                actor_user_id, reason, state_version, occurred_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                event_id,
                submission_id,
                event_type,
                previous_status.value if previous_status else None,
                new_status.value,
                actor_user_id,
                reason,
                state_version,
                occurred_at,
            ),
        )

    @staticmethod
    def _event_type(target: AcademicSubmissionStatus) -> str:
        return {
            AcademicSubmissionStatus.SUBMITTED: "SUBMITTED",
            AcademicSubmissionStatus.UNDER_REVIEW: "UNDER_REVIEW",
            AcademicSubmissionStatus.NEEDS_INFORMATION: "NEEDS_INFORMATION",
            AcademicSubmissionStatus.CANCELLED: "CANCELLED",
        }.get(target, target.value)

    @staticmethod
    def _submission(row: dict[str, object]) -> AcademicSubmission:
        return AcademicSubmission(
            submission_id=str(row["submission_id"]),
            student_user_id=str(row["student_user_id"]),
            binding_id=str(row["binding_id"]),
            course_id=str(row["course_id"]),
            grade_id=str(row["grade_id"]),
            activity_id=str(row["activity_id"]),
            activity_version_id=str(row["activity_version_id"]),
            form_data=dict(row["form_data"]),
            observations=str(row["observations"]) if row["observations"] is not None else None,
            status=AcademicSubmissionStatus(str(row["status"])),
            state_version=int(row["state_version"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            submitted_at=row["submitted_at"],
            decided_at=row["decided_at"],
            recognized_hours=int(row["recognized_hours"]),
            decision_reason=str(row["decision_reason"]) if row["decision_reason"] is not None else None,
        )

    @staticmethod
    def _evidence(row: dict[str, object]) -> SubmissionEvidence:
        return SubmissionEvidence(
            evidence_id=str(row["evidence_id"]),
            submission_id=str(row["submission_id"]),
            position=int(row["position"]),
            original_filename=str(row["original_filename"]),
            storage_reference=str(row["storage_reference"]),
            content_hash_algorithm=str(row["content_hash_algorithm"]),
            content_hash=str(row["content_hash"]),
            extension=str(row["extension"]),
            size_bytes=int(row["size_bytes"]),
            mime_type=str(row["mime_type"]),
            uploaded_at=row["uploaded_at"],
            complement_request_id=(
                str(row["complement_request_id"])
                if row.get("complement_request_id") is not None
                else None
            ),
            replaces_evidence_id=(
                str(row["replaces_evidence_id"])
                if row.get("replaces_evidence_id") is not None
                else None
            ),
        )

    @staticmethod
    def _complement_request(row: dict[str, object]) -> SubmissionComplementRequest:
        requested_fields = row.get("requested_form_fields") or []
        return SubmissionComplementRequest(
            request_id=str(row["request_id"]),
            submission_id=str(row["submission_id"]),
            requested_by=str(row["requested_by"]),
            requested_at=row["requested_at"],
            requested_form_fields=tuple(str(item) for item in requested_fields),
            request_evidence=bool(row["request_evidence"]),
            request_observations=bool(row["request_observations"]),
            instruction=str(row["instruction"]),
            round_number=int(row["round_number"]),
            response_id=(str(row["response_id"]) if row.get("response_id") is not None else None),
            responded_at=row.get("responded_at"),
            previous_form_data=(
                dict(row["previous_form_data"])
                if row.get("previous_form_data") is not None
                else None
            ),
            response_form_data=(
                dict(row["response_form_data"])
                if row.get("response_form_data") is not None
                else None
            ),
            previous_observations=(
                str(row["previous_observations"])
                if row.get("previous_observations") is not None
                else None
            ),
            response_observations=(
                str(row["response_observations"])
                if row.get("response_observations") is not None
                else None
            ),
            result_observations=(
                str(row["result_observations"])
                if row.get("result_observations") is not None
                else None
            ),
            response_evidence_id=(
                str(row["response_evidence_id"])
                if row.get("response_evidence_id") is not None
                else None
            ),
        )

    @staticmethod
    def _snapshot(row: dict[str, object]) -> SubmissionDecisionSnapshot:
        return SubmissionDecisionSnapshot(
            snapshot_id=str(row["snapshot_id"]),
            submission_id=str(row["submission_id"]),
            event_id=str(row["event_id"]),
            outcome=AcademicSubmissionStatus(str(row["outcome"])),
            recognized_hours=int(row["recognized_hours"]),
            snapshot=dict(row["snapshot"]),
            decided_by=str(row["decided_by"]),
            decided_at=row["decided_at"],
        )

    @staticmethod
    def _timeline(row: dict[str, object]) -> SubmissionTimelineEntry:
        return SubmissionTimelineEntry(
            event_id=str(row["event_id"]),
            submission_id=str(row["submission_id"]),
            event_type=str(row["event_type"]),
            previous_status=(
                AcademicSubmissionStatus(str(row["previous_status"]))
                if row["previous_status"] is not None
                else None
            ),
            new_status=AcademicSubmissionStatus(str(row["new_status"])),
            actor_user_id=str(row["actor_user_id"]),
            reason=str(row["reason"]) if row["reason"] is not None else None,
            occurred_at=row["occurred_at"],
            state_version=int(row["state_version"]),
        )
