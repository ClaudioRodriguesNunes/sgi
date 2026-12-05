from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Protocol

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.notifications import NotificationChannel, NotificationEventType
from backend.app.domain.operations import (
    NotificationOutboxItem,
    OutboxStatus,
    Task,
    TaskResultKind,
    TaskStatus,
    TaskType,
    next_retry_at,
    sanitize_failure_code,
)


class TransactionalOperationalEventWriter(Protocol):
    def append_outbox_and_task_in_transaction(
        self,
        outbox_item: NotificationOutboxItem,
        task: Task,
        connection: Connection[dict[str, object]],
    ) -> None:
        """Persist outbox and task using the caller-owned academic transaction."""


class PostgresOperationalRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def append_outbox_and_task_in_transaction(
        self,
        outbox_item: NotificationOutboxItem,
        task: Task,
        connection: Connection[dict[str, object]],
    ) -> None:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO sgi_notification_outbox (
                    outbox_id, event_type, related_entity_type, related_entity_id,
                    course_id, recipient_user_id, channel, status, idempotency_key,
                    correlation_id, title, message, attempt_count, next_attempt_at,
                    last_error_code, created_at, updated_at, event_reason,
                    academic_state, operational_state, revision_id,
                    terminal_generation
                ) VALUES (
                    %(outbox_id)s, %(event_type)s, %(related_entity_type)s,
                    %(related_entity_id)s, %(course_id)s, %(recipient_user_id)s,
                    %(channel)s, %(status)s, %(idempotency_key)s,
                    %(correlation_id)s, %(title)s, %(message)s, %(attempt_count)s,
                    %(next_attempt_at)s, %(last_error_code)s, %(created_at)s,
                    %(updated_at)s, %(event_reason)s, %(academic_state)s,
                    %(operational_state)s, %(revision_id)s,
                    %(terminal_generation)s
                )
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                _outbox_params(outbox_item),
            )
            cursor.execute(
                """
                INSERT INTO sgi_task_queue (
                    task_id, task_type, idempotency_key, status, priority,
                    attempt_count, max_attempts, next_attempt_at, timeout_seconds,
                    deadline_at,
                    lease_owner, lease_expires_at, correlation_id,
                    related_entity_type, related_entity_id, course_id, failure_code,
                    metadata, created_at, updated_at, started_at, completed_at,
                    failed_at, failure_generation, created_by_user_id,
                    cancel_requested_at, cancel_requested_by_user_id,
                    progress_current, progress_total, progress_unit,
                    failure_recoverable, execution_generation, lease_token,
                    result_kind, result_reference
                ) VALUES (
                    %(task_id)s, %(task_type)s, %(idempotency_key)s, %(status)s,
                    %(priority)s, %(attempt_count)s, %(max_attempts)s,
                    %(next_attempt_at)s, %(timeout_seconds)s, %(deadline_at)s,
                    %(lease_owner)s,
                    %(lease_expires_at)s, %(correlation_id)s,
                    %(related_entity_type)s, %(related_entity_id)s, %(course_id)s,
                    %(failure_code)s, %(metadata)s, %(created_at)s, %(updated_at)s,
                    %(started_at)s, %(completed_at)s, %(failed_at)s,
                    %(failure_generation)s, %(created_by_user_id)s,
                    %(cancel_requested_at)s, %(cancel_requested_by_user_id)s,
                    %(progress_current)s, %(progress_total)s, %(progress_unit)s,
                    %(failure_recoverable)s, %(execution_generation)s,
                    %(lease_token)s, %(result_kind)s, %(result_reference)s
                )
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                _task_params(task),
            )

    def append_outbox_and_task(
        self, outbox_item: NotificationOutboxItem, task: Task
    ) -> None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            self.append_outbox_and_task_in_transaction(outbox_item, task, connection)
            connection.commit()

    def list_terminal_alert_recipients(self, task: Task) -> list[str]:
        if task.course_id is None:
            return []
        source_event_type = str(task.metadata.get("event_type") or "")
        functional_capability = (
            "MANAGE_INSTITUTIONAL_FOLLOWUP"
            if source_event_type
            == NotificationEventType.CONFIRMACAO_ACADEMICA_REGISTRADA.value
            else "VALIDATE_CERTIFICATES"
        )
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT assignment.user_id
                FROM sgi_validator_courses AS assignment
                JOIN sgi_courses AS course
                  ON course.course_id = assignment.course_id
                 AND course.active = TRUE
                JOIN sgi_user_capability_grants AS reprocess
                  ON reprocess.user_id = assignment.user_id
                 AND reprocess.capability = 'REPROCESS_TASKS'
                 AND reprocess.active = TRUE
                JOIN sgi_user_capability_grants AS functional
                  ON functional.user_id = assignment.user_id
                 AND functional.capability = %(functional_capability)s
                 AND functional.active = TRUE
                WHERE assignment.course_id = %(course_id)s
                  AND assignment.active = TRUE
                ORDER BY assignment.user_id
                """,
                {
                    "course_id": task.course_id,
                    "functional_capability": functional_capability,
                },
            ).fetchall()
        return [str(row["user_id"]) for row in rows]

    def get_outbox_item(self, outbox_id: str) -> NotificationOutboxItem | None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT * FROM sgi_notification_outbox WHERE outbox_id = %s",
                (outbox_id,),
            ).fetchone()
        return _outbox_from_row(row) if row is not None else None

    def get_recipient_email(self, user_id: str) -> str | None:
        """Resolve the current active identity immediately before academic dispatch."""
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT email
                FROM sgi_user_accounts
                WHERE user_id = %s
                  AND active = TRUE
                  AND status = 'ATIVA'
                  AND email IS NOT NULL
                  AND btrim(email) <> ''
                """,
                (user_id,),
            ).fetchone()
        return str(row["email"]).strip().lower() if row is not None else None

    def get_task(self, task_id: str) -> Task | None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT * FROM sgi_task_queue WHERE task_id = %s",
                (task_id,),
            ).fetchone()
        return _task_from_row(row) if row is not None else None

    def can_access_task(self, task_id: str, user_id: str) -> bool:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT task.task_type, task.created_by_user_id, account.profile,
                       task.metadata->>'report_type' AS report_type
                FROM sgi_task_queue task
                JOIN sgi_user_accounts account ON account.user_id = %(user_id)s
                WHERE task.task_id = %(task_id)s
                """,
                {"task_id": task_id, "user_id": user_id},
            ).fetchone()
            if row is None:
                return False
            if (
                row["task_type"] == TaskType.GENERATE_REPORT_CSV.value
                and row["profile"] == "ALUNO"
            ):
                # EXPORT_DATA is never a student capability, including for
                # legacy/inconsistent persisted grants.
                return False
            dashboard = row["report_type"] in {
                "VALIDATOR_DASHBOARD",
                "ADMIN_DASHBOARD",
            }
            required_capabilities = (
                ("VIEW_OPERATIONAL_REPORTS", "EXPORT_DATA")
                if row["task_type"] == TaskType.GENERATE_REPORT_CSV.value
                else ("VIEW_DASHBOARDS",)
                if dashboard
                else ("VIEW_OPERATIONAL_REPORTS",)
                if row["task_type"] == TaskType.GENERATE_REPORT_SNAPSHOT.value
                else ("REPROCESS_TASKS",)
            )
            capability = connection.execute(
                """
                SELECT COUNT(DISTINCT capability) = %(required_count)s AS allowed
                FROM sgi_user_capability_grants
                WHERE user_id = %(user_id)s AND capability = ANY(%(capabilities)s)
                  AND active = TRUE
                """,
                {
                    "user_id": user_id,
                    "capabilities": list(required_capabilities),
                    "required_count": len(required_capabilities),
                },
            ).fetchone()
            if not capability or not capability["allowed"]:
                return False
            report_task = row["task_type"] in {
                TaskType.GENERATE_REPORT_SNAPSHOT.value,
                TaskType.GENERATE_REPORT_CSV.value,
            }
            if not report_task:
                return True
            if row["created_by_user_id"] != user_id:
                if dashboard:
                    return False
                operator = connection.execute(
                    """SELECT EXISTS (
                           SELECT 1 FROM sgi_user_capability_grants
                           WHERE user_id=%s AND capability='REPROCESS_TASKS' AND active=TRUE
                       ) AS allowed""",
                    (user_id,),
                ).fetchone()
                if not operator or not operator["allowed"]:
                    return False
            if row["profile"] == "ADMINISTRADOR":
                return True
            if row["profile"] == "ALUNO":
                return row["created_by_user_id"] == user_id
            course_scope = connection.execute(
                """
                SELECT NOT EXISTS (
                    SELECT course_id FROM (
                        SELECT course_id FROM sgi_report_execution_courses
                        WHERE execution_id = (SELECT execution_id FROM sgi_report_executions WHERE task_id=%(task_id)s)
                        UNION
                        SELECT course_id FROM sgi_report_export_courses
                        WHERE export_id = (SELECT export_id FROM sgi_report_exports WHERE task_id=%(task_id)s)
                    ) required
                    WHERE NOT EXISTS (
                        SELECT 1 FROM sgi_validator_courses assignment
                        JOIN sgi_courses course
                          ON course.course_id = assignment.course_id
                         AND course.active = TRUE
                        WHERE assignment.user_id=%(user_id)s
                          AND assignment.course_id=required.course_id
                          AND assignment.active=TRUE
                          AND assignment.valid_from <= NOW()
                          AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
                    )
                ) AS allowed
                """,
                {"task_id": task_id, "user_id": user_id},
            ).fetchone()
        return bool(course_scope and course_scope["allowed"])

    def cancel_task(
        self,
        task_id: str,
        *,
        requested_by_user_id: str,
        now: datetime | None = None,
    ) -> tuple[Task | None, bool]:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM sgi_task_queue WHERE task_id=%s FOR UPDATE",
                    (task_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return None, False
                task = _task_from_row(row)
                if task.status is TaskStatus.CANCELLED:
                    return task, False
                if task.status in {TaskStatus.PENDING, TaskStatus.RETRY_SCHEDULED}:
                    cursor.execute(
                        """
                        UPDATE sgi_task_queue
                        SET status='CANCELLED', cancel_requested_at=%(now)s,
                            cancel_requested_by_user_id=%(user_id)s,
                            lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL,
                            completed_at=%(now)s, updated_at=%(now)s
                        WHERE task_id=%(task_id)s AND status IN ('PENDING','RETRY_SCHEDULED')
                        RETURNING *
                        """,
                        {"now": current_time, "user_id": requested_by_user_id, "task_id": task_id},
                    )
                    updated = cursor.fetchone()
                    connection.commit()
                    return (_task_from_row(updated) if updated else task), False
                if task.status is TaskStatus.RUNNING and task.task_type in {
                    TaskType.GENERATE_REPORT_SNAPSHOT,
                    TaskType.GENERATE_REPORT_CSV,
                }:
                    cursor.execute(
                        """
                        UPDATE sgi_task_queue
                        SET cancel_requested_at=COALESCE(cancel_requested_at,%(now)s),
                            cancel_requested_by_user_id=COALESCE(cancel_requested_by_user_id,%(user_id)s),
                            updated_at=%(now)s
                        WHERE task_id=%(task_id)s AND status='RUNNING'
                        RETURNING *
                        """,
                        {"now": current_time, "user_id": requested_by_user_id, "task_id": task_id},
                    )
                    updated = cursor.fetchone()
                    connection.commit()
                    return (_task_from_row(updated) if updated else task), True
                return task, False

    def heartbeat_task(
        self,
        task: Task,
        *,
        progress_current: int,
        progress_total: int | None = None,
        lease_seconds: int = 30,
        now: datetime | None = None,
    ) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_task_queue
                SET progress_current=%(current)s, progress_total=%(total)s,
                    progress_unit='ROWS', lease_expires_at=%(lease_expires_at)s,
                    updated_at=%(now)s
                WHERE task_id=%(task_id)s AND status='RUNNING'
                  AND lease_owner=%(lease_owner)s AND lease_token=%(lease_token)s
                  AND execution_generation=%(generation)s
                  AND cancel_requested_at IS NULL
                  AND (progress_current IS NULL OR progress_current <= %(current)s)
                """,
                {
                    "current": progress_current,
                    "total": progress_total,
                    "lease_expires_at": current_time + timedelta(seconds=lease_seconds),
                    "now": current_time,
                    "task_id": task.task_id,
                    "lease_owner": task.lease_owner,
                    "lease_token": task.lease_token,
                    "generation": task.execution_generation,
                },
            )
            connection.commit()
        return result.rowcount == 1

    def mark_task_cancelled(self, task: Task, *, now: datetime | None = None) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_task_queue
                SET status='CANCELLED', lease_owner=NULL, lease_token=NULL,
                    lease_expires_at=NULL, completed_at=%(now)s, updated_at=%(now)s
                WHERE task_id=%(task_id)s AND status='RUNNING'
                  AND lease_owner=%(lease_owner)s AND lease_token=%(lease_token)s
                  AND execution_generation=%(generation)s
                  AND cancel_requested_at IS NOT NULL
                """,
                {
                    "now": current_time,
                    "task_id": task.task_id,
                    "lease_owner": task.lease_owner,
                    "lease_token": task.lease_token,
                    "generation": task.execution_generation,
                },
            )
            connection.commit()
        return result.rowcount == 1

    def claim_due_tasks(
        self,
        *,
        worker_id: str,
        limit: int = 1,
        lease_seconds: int = 720,
        now: datetime | None = None,
    ) -> list[Task]:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        lease_expires_at = current_time + timedelta(seconds=lease_seconds)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_task_queue
                    SET status='FAILED_FINAL',
                        failure_code='DEADLINE_EXCEEDED',
                        failure_recoverable=TRUE,
                        failed_at=%(now)s,
                        lease_owner=NULL,
                        lease_token=NULL,
                        lease_expires_at=NULL,
                        updated_at=%(now)s
                    WHERE status IN ('PENDING', 'RETRY_SCHEDULED')
                      AND deadline_at IS NOT NULL
                      AND deadline_at <= %(now)s
                    """,
                    {"now": current_time},
                )
                cursor.execute(
                    """
                    UPDATE sgi_task_queue
                    SET status='CANCELLED', lease_owner=NULL, lease_token=NULL,
                        lease_expires_at=NULL, completed_at=%(now)s, updated_at=%(now)s
                    WHERE status='RUNNING' AND cancel_requested_at IS NOT NULL
                      AND lease_expires_at <= %(now)s
                    """,
                    {"now": current_time},
                )
                cursor.execute(
                    """
                    WITH candidates AS (
                        SELECT task_id
                        FROM sgi_task_queue
                        WHERE (
                            status IN ('PENDING', 'RETRY_SCHEDULED')
                            OR (status = 'RUNNING' AND lease_expires_at <= %(now)s)
                        )
                          AND cancel_requested_at IS NULL
                          AND next_attempt_at <= %(now)s
                          AND (deadline_at IS NULL OR deadline_at > %(now)s)
                        ORDER BY priority ASC, created_at ASC, task_id ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT %(limit)s
                    )
                    UPDATE sgi_task_queue AS task
                    SET status = 'RUNNING',
                        lease_owner = %(worker_id)s,
                        lease_token = md5(random()::text || clock_timestamp()::text || task.task_id),
                        lease_expires_at = %(lease_expires_at)s,
                        attempt_count = task.attempt_count + 1,
                        started_at = COALESCE(task.started_at, %(now)s),
                        updated_at = %(now)s
                    FROM candidates
                    WHERE task.task_id = candidates.task_id
                    RETURNING task.*
                    """,
                    {
                        "now": current_time,
                        "limit": limit,
                        "worker_id": worker_id,
                        "lease_expires_at": lease_expires_at,
                    },
                )
                rows = cursor.fetchall()
            connection.commit()
        return [_task_from_row(row) for row in rows]

    def mark_task_succeeded(self, task: Task, *, now: datetime | None = None) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_task_queue
                SET status = 'SUCCEEDED',
                    lease_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL,
                    completed_at = %s,
                    updated_at = %s
                WHERE task_id = %s
                  AND status = 'RUNNING'
                   AND lease_owner = %s
                   AND lease_token = %s
                   AND execution_generation = %s
                   AND lease_expires_at > %s
                   AND cancel_requested_at IS NULL
                """,
                (
                    current_time,
                    current_time,
                    task.task_id,
                    task.lease_owner,
                    task.lease_token,
                    task.execution_generation,
                    current_time,
                ),
            )
            connection.commit()
        return result.rowcount == 1

    def record_academic_identity_version(
        self,
        task: Task,
        identity_version: int,
        *,
        now: datetime | None = None,
    ) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_task_queue
                SET metadata = COALESCE(metadata, '{}'::jsonb)
                    || jsonb_build_object('identity_version', %s),
                    updated_at = %s
                WHERE task_id = %s
                  AND status = 'RUNNING'
                  AND lease_owner = %s
                  AND lease_token = %s
                  AND execution_generation = %s
                  AND lease_expires_at > %s
                """,
                (
                    identity_version,
                    current_time,
                    task.task_id,
                    task.lease_owner,
                    task.lease_token,
                    task.execution_generation,
                    current_time,
                ),
            )
            connection.commit()
        return result.rowcount == 1

    def mark_task_succeeded_and_outbox_delivered(
        self,
        task: Task,
        outbox_id: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_task_queue
                    SET status = 'SUCCEEDED',
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        completed_at = %(now)s,
                        updated_at = %(now)s
                    WHERE task_id = %(task_id)s
                      AND status = 'RUNNING'
                      AND lease_owner = %(lease_owner)s
                      AND lease_token = %(lease_token)s
                      AND execution_generation = %(generation)s
                      AND lease_expires_at > %(now)s
                      AND cancel_requested_at IS NULL
                    """,
                    {
                        "now": current_time,
                        "task_id": task.task_id,
                        "lease_owner": task.lease_owner,
                        "lease_token": task.lease_token,
                        "generation": task.execution_generation,
                    },
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return False
                cursor.execute(
                    """
                    UPDATE sgi_notification_outbox
                    SET status = 'DELIVERED',
                        updated_at = %(now)s,
                        attempt_count = attempt_count + 1,
                        last_error_code = NULL
                    WHERE outbox_id = %(outbox_id)s
                      AND status IN ('PENDING', 'TASK_CREATED')
                    """,
                    {"now": current_time, "outbox_id": outbox_id},
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return False
            connection.commit()
        return True

    def mark_task_failed(
        self,
        task: Task,
        *,
        failure_code: str,
        recoverable: bool = True,
        retryable: bool = True,
        now: datetime | None = None,
    ) -> TaskStatus:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        base_seconds = int(task.metadata.get("backoff_base_seconds", 60))
        cap_seconds = int(task.metadata.get("backoff_cap_seconds", 3600))
        retry_at = next_retry_at(
            current_time,
            task.attempt_count,
            base_seconds=base_seconds,
            cap_seconds=cap_seconds,
        )
        deadline_reached = task.deadline_at is not None and (
            current_time >= task.deadline_at or retry_at >= task.deadline_at
        )
        final_failure = (
            not recoverable
            or not retryable
            or task.attempt_count >= task.max_attempts
            or deadline_reached
        )
        status = TaskStatus.FAILED_FINAL if final_failure else TaskStatus.RETRY_SCHEDULED
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_task_queue
                SET status = %s,
                    lease_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL,
                    next_attempt_at = %s,
                    failure_code = %s,
                    failure_recoverable = %s,
                    progress_current = CASE WHEN %s THEN progress_current ELSE NULL END,
                    progress_total = CASE WHEN %s THEN progress_total ELSE NULL END,
                    progress_unit = CASE WHEN %s THEN progress_unit ELSE NULL END,
                    failed_at = CASE WHEN %s THEN %s ELSE failed_at END,
                    updated_at = %s
                WHERE task_id = %s
                  AND status = 'RUNNING'
                   AND lease_owner = %s
                   AND lease_token = %s
                   AND execution_generation = %s
                   AND lease_expires_at > %s
                """,
                (
                    status.value,
                    retry_at,
                    sanitize_failure_code(failure_code),
                    final_failure and recoverable,
                    final_failure,
                    final_failure,
                    final_failure,
                    final_failure,
                    current_time,
                    current_time,
                    task.task_id,
                    task.lease_owner,
                    task.lease_token,
                    task.execution_generation,
                    current_time,
                ),
            )
            connection.commit()
        return status

    def mark_task_failed_and_outbox_failed(
        self,
        task: Task,
        outbox_id: str,
        *,
        failure_code: str,
        recoverable: bool = True,
        retryable: bool = True,
        now: datetime | None = None,
    ) -> TaskStatus | None:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        base_seconds = int(task.metadata.get("backoff_base_seconds", 60))
        cap_seconds = int(task.metadata.get("backoff_cap_seconds", 3600))
        retry_at = next_retry_at(
            current_time,
            task.attempt_count,
            base_seconds=base_seconds,
            cap_seconds=cap_seconds,
        )
        deadline_reached = task.deadline_at is not None and (
            current_time >= task.deadline_at or retry_at >= task.deadline_at
        )
        final_failure = (
            not recoverable
            or not retryable
            or task.attempt_count >= task.max_attempts
            or deadline_reached
        )
        status = TaskStatus.FAILED_FINAL if final_failure else TaskStatus.RETRY_SCHEDULED
        with psycopg.connect(self._dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_task_queue
                    SET status = %(status)s,
                        lease_owner = NULL,
                        lease_token = NULL,
                        lease_expires_at = NULL,
                        next_attempt_at = %(retry_at)s,
                        failure_code = %(failure_code)s,
                        failure_recoverable = %(failure_recoverable)s,
                        progress_current = CASE WHEN %(final_failure)s THEN progress_current ELSE NULL END,
                        progress_total = CASE WHEN %(final_failure)s THEN progress_total ELSE NULL END,
                        progress_unit = CASE WHEN %(final_failure)s THEN progress_unit ELSE NULL END,
                        failed_at = CASE WHEN %(final_failure)s THEN %(now)s ELSE failed_at END,
                        updated_at = %(now)s
                    WHERE task_id = %(task_id)s
                      AND status = 'RUNNING'
                      AND lease_owner = %(lease_owner)s
                      AND lease_token = %(lease_token)s
                      AND execution_generation = %(generation)s
                      AND lease_expires_at > %(now)s
                    """,
                    {
                        "status": status.value,
                        "retry_at": retry_at,
                        "failure_code": sanitize_failure_code(failure_code),
                        "failure_recoverable": final_failure and recoverable,
                        "final_failure": final_failure,
                        "now": current_time,
                        "task_id": task.task_id,
                        "lease_owner": task.lease_owner,
                        "lease_token": task.lease_token,
                        "generation": task.execution_generation,
                    },
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return None
                cursor.execute(
                    """
                    UPDATE sgi_notification_outbox
                    SET status = CASE WHEN %(final_failure)s THEN 'FAILED' ELSE 'PENDING' END,
                        updated_at = %(now)s,
                        attempt_count = attempt_count + 1,
                        next_attempt_at = CASE
                            WHEN %(final_failure)s THEN NULL
                            ELSE %(retry_at)s
                        END,
                        last_error_code = %(failure_code)s
                    WHERE outbox_id = %(outbox_id)s
                      AND status IN ('PENDING', 'TASK_CREATED')
                    """,
                    {
                        "final_failure": final_failure,
                        "now": current_time,
                        "retry_at": retry_at,
                        "failure_code": sanitize_failure_code(failure_code),
                        "outbox_id": outbox_id,
                    },
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return None
            connection.commit()
        return status

    def mark_outbox_delivered(
        self,
        outbox_id: str,
        *,
        task: Task,
        now: datetime | None = None,
    ) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_notification_outbox
                SET status = 'DELIVERED',
                    updated_at = %s,
                    attempt_count = attempt_count + 1,
                    last_error_code = NULL
                WHERE outbox_id = %s
                  AND status IN ('PENDING', 'TASK_CREATED')
                  AND EXISTS (
                      SELECT 1
                      FROM sgi_task_queue AS task_row
                      WHERE task_row.task_id = %s
                        AND task_row.status = 'RUNNING'
                        AND task_row.lease_owner = %s
                        AND task_row.lease_token = %s
                        AND task_row.execution_generation = %s
                        AND task_row.lease_expires_at > %s
                        AND task_row.metadata->>'outbox_id' = %s
                  )
                """,
                (
                    current_time,
                    outbox_id,
                    task.task_id,
                    task.lease_owner,
                    task.lease_token,
                    task.execution_generation,
                    current_time,
                    outbox_id,
                ),
            )
            connection.commit()
        return result.rowcount == 1

    def mark_outbox_failed(
        self,
        outbox_id: str,
        *,
        task: Task,
        failure_code: str,
        final: bool,
        now: datetime | None = None,
    ) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_notification_outbox
                SET status = %s,
                    updated_at = %s,
                    attempt_count = attempt_count + 1,
                    next_attempt_at = %s,
                    last_error_code = %s
                WHERE outbox_id = %s
                  AND status IN ('PENDING', 'TASK_CREATED')
                  AND EXISTS (
                      SELECT 1
                      FROM sgi_task_queue AS task_row
                      WHERE task_row.task_id = %s
                        AND task_row.status = 'RUNNING'
                        AND task_row.lease_owner = %s
                        AND task_row.lease_token = %s
                        AND task_row.execution_generation = %s
                        AND task_row.lease_expires_at > %s
                        AND task_row.metadata->>'outbox_id' = %s
                  )
                """,
                (
                    OutboxStatus.FAILED.value if final else OutboxStatus.PENDING.value,
                    current_time,
                    None if final else next_retry_at(current_time, 1),
                    sanitize_failure_code(failure_code),
                    outbox_id,
                    task.task_id,
                    task.lease_owner,
                    task.lease_token,
                    task.execution_generation,
                    current_time,
                    outbox_id,
                ),
            )
            connection.commit()
        return result.rowcount == 1

    def list_reconciliation_items(self) -> list[dict[str, object]]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT 'OUTBOX_WITHOUT_TASK' AS issue, outbox.outbox_id AS item_id,
                       outbox.related_entity_id, outbox.course_id, outbox.correlation_id
                FROM sgi_notification_outbox AS outbox
                LEFT JOIN sgi_task_queue AS task
                  ON task.metadata->>'outbox_id' = outbox.outbox_id
                WHERE task.task_id IS NULL
                UNION ALL
                SELECT 'TASK_WITHOUT_OUTBOX' AS issue, task.task_id AS item_id,
                       task.related_entity_id, task.course_id, task.correlation_id
                FROM sgi_task_queue AS task
                LEFT JOIN sgi_notification_outbox AS outbox
                  ON task.metadata->>'outbox_id' = outbox.outbox_id
                WHERE task.task_type IN (
                    'DELIVER_INTERNAL_NOTIFICATION', 'DELIVER_ACADEMIC_EMAIL'
                )
                  AND outbox.outbox_id IS NULL
                UNION ALL
                SELECT 'EXPIRED_LEASE' AS issue, task.task_id AS item_id,
                       task.related_entity_id, task.course_id, task.correlation_id
                FROM sgi_task_queue AS task
                WHERE task.status = 'RUNNING'
                  AND task.lease_expires_at <= NOW()
                UNION ALL
                SELECT 'CANCEL_PENDING_EXPIRED_LEASE' AS issue, task.task_id AS item_id,
                       task.related_entity_id, task.course_id, task.correlation_id
                FROM sgi_task_queue AS task
                WHERE task.status = 'RUNNING'
                  AND task.cancel_requested_at IS NOT NULL
                  AND task.lease_expires_at <= NOW()
                UNION ALL
                SELECT 'FINAL_FAILURE' AS issue, task.task_id AS item_id,
                       task.related_entity_id, task.course_id, task.correlation_id
                FROM sgi_task_queue AS task
                WHERE task.status = 'FAILED_FINAL'
                UNION ALL
                SELECT 'PENDING_OUTBOX' AS issue, outbox.outbox_id AS item_id,
                       outbox.related_entity_id, outbox.course_id, outbox.correlation_id
                FROM sgi_notification_outbox AS outbox
                WHERE outbox.status IN ('PENDING', 'TASK_CREATED', 'FAILED')
                ORDER BY issue, item_id
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def reprocess_task(self, task_id: str, *, now: datetime | None = None) -> bool:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute(
                """
                UPDATE sgi_task_queue
                SET status = 'PENDING',
                    lease_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL,
                    next_attempt_at = %s,
                    failure_code = NULL,
                    failure_recoverable = FALSE,
                    attempt_count = 0,
                    failure_generation = failure_generation + 1,
                    execution_generation = execution_generation + 1,
                    progress_current = NULL,
                    progress_total = NULL,
                    progress_unit = NULL,
                    result_kind = NULL,
                    result_reference = NULL,
                    deadline_at = CASE
                        WHEN task_type = 'DELIVER_ACADEMIC_EMAIL'
                        THEN %s
                        ELSE deadline_at
                    END,
                    cancel_requested_at = NULL,
                    cancel_requested_by_user_id = NULL,
                    completed_at = NULL,
                    failed_at = NULL,
                    updated_at = %s
                WHERE task_id = %s
                  AND (
                      (status = 'FAILED_FINAL' AND failure_recoverable = TRUE)
                      OR (
                          metadata->>'report_type' IN ('VALIDATOR_DASHBOARD','ADMIN_DASHBOARD')
                          AND status IN ('SUCCEEDED','FAILED_FINAL','CANCELLED')
                      )
                  )
                """,
                (current_time, current_time + timedelta(seconds=3600), current_time, task_id),
            )
            connection.commit()
        return result.rowcount == 1

    def can_reprocess_task(self, task_id: str, user_id: str) -> bool:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT task.course_id, task.metadata->>'event_type' AS event_type,
                       task.metadata->>'report_type' AS report_type,
                       task.task_type, task.status, task.failure_recoverable,
                       task.created_by_user_id,
                       (SELECT profile FROM sgi_user_accounts WHERE user_id=%(user_id)s) AS profile
                FROM sgi_task_queue AS task
                WHERE task.task_id = %(task_id)s
                """,
                {"task_id": task_id, "user_id": user_id},
            ).fetchone()
            if row is None:
                return False
            if (
                row["task_type"] == TaskType.GENERATE_REPORT_CSV.value
                and row["profile"] == "ALUNO"
            ):
                return False
            if row["task_type"] in {
                TaskType.GENERATE_REPORT_SNAPSHOT.value,
                TaskType.GENERATE_REPORT_CSV.value,
            }:
                dashboard = row["report_type"] in {
                    "VALIDATOR_DASHBOARD",
                    "ADMIN_DASHBOARD",
                }
                if dashboard:
                    if row["status"] not in {
                        TaskStatus.SUCCEEDED.value,
                        TaskStatus.FAILED_FINAL.value,
                        TaskStatus.CANCELLED.value,
                    }:
                        return False
                    capabilities = ["REPROCESS_TASKS", "VIEW_DASHBOARDS"]
                else:
                    if row["status"] != TaskStatus.FAILED_FINAL.value or not row["failure_recoverable"]:
                        return False
                    capabilities = ["REPROCESS_TASKS", "VIEW_OPERATIONAL_REPORTS"]
                if row["task_type"] == TaskType.GENERATE_REPORT_CSV.value:
                    capabilities.append("EXPORT_DATA")
                authorized = connection.execute(
                    """
                    SELECT COUNT(DISTINCT capability) = %(required_count)s AS allowed
                    FROM sgi_user_capability_grants
                    WHERE user_id = %(user_id)s
                      AND capability = ANY(%(capabilities)s)
                      AND active = TRUE
                    """,
                    {
                        "user_id": user_id,
                        "capabilities": capabilities,
                        "required_count": len(capabilities),
                    },
                ).fetchone()
                if not authorized or not authorized["allowed"]:
                    return False
                if row["profile"] == "ADMINISTRADOR":
                    return True
                scoped = connection.execute(
                    """
                    SELECT NOT EXISTS (
                        SELECT course_id FROM (
                            SELECT course_id FROM sgi_report_execution_courses
                            WHERE execution_id=(SELECT execution_id FROM sgi_report_executions WHERE task_id=%(task_id)s)
                            UNION
                            SELECT course_id FROM sgi_report_export_courses
                            WHERE export_id=(SELECT export_id FROM sgi_report_exports WHERE task_id=%(task_id)s)
                        ) required
                        WHERE NOT EXISTS (
                            SELECT 1 FROM sgi_validator_courses assignment
                            JOIN sgi_courses course
                              ON course.course_id = assignment.course_id
                             AND course.active = TRUE
                            WHERE assignment.user_id=%(user_id)s
                              AND assignment.course_id=required.course_id
                              AND assignment.active=TRUE
                              AND assignment.valid_from <= NOW()
                              AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
                        )
                    ) AS allowed
                    """,
                    {"task_id": task_id, "user_id": user_id},
                ).fetchone()
                return bool(scoped and scoped["allowed"])
            if row["status"] != TaskStatus.FAILED_FINAL.value or not row["failure_recoverable"]:
                return False
            event_type = str(row.get("event_type") or "")
            mission_events = {
                NotificationEventType.SUBMISSAO_RECEBIDA.value,
                NotificationEventType.REENVIO_RECEBIDO.value,
                NotificationEventType.CORRECAO_SOLICITADA.value,
                NotificationEventType.APROVACAO_DOCENTE_REGISTRADA.value,
                NotificationEventType.REPROVACAO_DOCENTE_REGISTRADA.value,
                NotificationEventType.CONFIRMACAO_ACADEMICA_REGISTRADA.value,
                NotificationEventType.PENDENCIA_VALIDACAO_CRIADA.value,
                NotificationEventType.INTERVENCAO_OPERACIONAL_REQUERIDA.value,
            }
            if event_type not in mission_events:
                return True
            if row["course_id"] is None:
                return False
            functional_capability = (
                "MANAGE_INSTITUTIONAL_FOLLOWUP"
                if event_type
                == NotificationEventType.CONFIRMACAO_ACADEMICA_REGISTRADA.value
                else "VALIDATE_CERTIFICATES"
            )
            authorized = connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM sgi_validator_courses AS assignment
                    JOIN sgi_courses AS course
                      ON course.course_id = assignment.course_id
                     AND course.active = TRUE
                    JOIN sgi_user_capability_grants AS reprocess
                      ON reprocess.user_id = assignment.user_id
                     AND reprocess.capability = 'REPROCESS_TASKS'
                     AND reprocess.active = TRUE
                    JOIN sgi_user_capability_grants AS functional
                      ON functional.user_id = assignment.user_id
                     AND functional.capability = %(functional_capability)s
                     AND functional.active = TRUE
                    WHERE assignment.user_id = %(user_id)s
                      AND assignment.course_id = %(course_id)s
                      AND assignment.active = TRUE
                      AND assignment.valid_from <= NOW()
                      AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
                ) AS allowed
                """,
                {
                    "user_id": user_id,
                    "course_id": str(row["course_id"]),
                    "functional_capability": functional_capability,
                },
            ).fetchone()
        return bool(authorized and authorized["allowed"])


def _outbox_params(outbox_item: NotificationOutboxItem) -> dict[str, object]:
    return {
        "outbox_id": outbox_item.outbox_id,
        "event_type": outbox_item.event_type.value,
        "related_entity_type": outbox_item.related_entity_type,
        "related_entity_id": outbox_item.related_entity_id,
        "course_id": outbox_item.course_id,
        "recipient_user_id": outbox_item.recipient_user_id,
        "channel": outbox_item.channel.value,
        "status": outbox_item.status.value,
        "idempotency_key": outbox_item.idempotency_key,
        "correlation_id": outbox_item.correlation_id,
        "title": outbox_item.title,
        "message": outbox_item.message,
        "attempt_count": outbox_item.attempt_count,
        "next_attempt_at": outbox_item.next_attempt_at,
        "last_error_code": outbox_item.last_error_code,
        "created_at": outbox_item.created_at,
        "updated_at": outbox_item.updated_at,
        "event_reason": outbox_item.event_reason,
        "academic_state": outbox_item.academic_state,
        "operational_state": outbox_item.operational_state,
        "revision_id": outbox_item.revision_id,
        "terminal_generation": outbox_item.terminal_generation,
    }


def _task_params(task: Task) -> dict[str, object]:
    return {
        "task_id": task.task_id,
        "task_type": task.task_type.value,
        "idempotency_key": task.idempotency_key,
        "status": task.status.value,
        "priority": task.priority,
        "attempt_count": task.attempt_count,
        "max_attempts": task.max_attempts,
        "next_attempt_at": task.next_attempt_at,
        "timeout_seconds": task.timeout_seconds,
        "deadline_at": task.deadline_at,
        "lease_owner": task.lease_owner,
        "lease_expires_at": task.lease_expires_at,
        "correlation_id": task.correlation_id,
        "related_entity_type": task.related_entity_type,
        "related_entity_id": task.related_entity_id,
        "course_id": task.course_id,
        "failure_code": task.failure_code,
        "metadata": Jsonb(dict(task.metadata)),
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "started_at": task.started_at,
        "completed_at": task.completed_at,
        "failed_at": task.failed_at,
        "failure_generation": task.failure_generation,
        "created_by_user_id": task.created_by_user_id,
        "cancel_requested_at": task.cancel_requested_at,
        "cancel_requested_by_user_id": task.cancel_requested_by_user_id,
        "progress_current": task.progress_current,
        "progress_total": task.progress_total,
        "progress_unit": task.progress_unit,
        "failure_recoverable": task.failure_recoverable,
        "execution_generation": task.execution_generation,
        "lease_token": task.lease_token,
        "result_kind": task.result_kind.value if task.result_kind else None,
        "result_reference": task.result_reference,
    }


def _outbox_from_row(row: dict[str, object]) -> NotificationOutboxItem:
    return NotificationOutboxItem(
        outbox_id=str(row["outbox_id"]),
        event_type=NotificationEventType(str(row["event_type"])),
        related_entity_type=str(row["related_entity_type"]),
        related_entity_id=str(row["related_entity_id"]),
        course_id=str(row["course_id"]) if row["course_id"] is not None else None,
        recipient_user_id=str(row["recipient_user_id"]),
        channel=NotificationChannel(str(row["channel"])),
        status=OutboxStatus(str(row["status"])),
        idempotency_key=str(row["idempotency_key"]),
        correlation_id=str(row["correlation_id"]),
        title=str(row["title"]),
        message=str(row["message"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        next_attempt_at=row["next_attempt_at"],
        attempt_count=int(row["attempt_count"]),
        last_error_code=(
            str(row["last_error_code"]) if row["last_error_code"] is not None else None
        ),
        event_reason=(str(row["event_reason"]) if row.get("event_reason") is not None else None),
        academic_state=(str(row["academic_state"]) if row.get("academic_state") is not None else None),
        operational_state=(str(row["operational_state"]) if row.get("operational_state") is not None else None),
        revision_id=(str(row["revision_id"]) if row.get("revision_id") is not None else None),
        terminal_generation=int(row.get("terminal_generation") or 0),
    )


def _task_from_row(row: dict[str, object]) -> Task:
    metadata = row["metadata"]
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    return Task(
        task_id=str(row["task_id"]),
        task_type=TaskType(str(row["task_type"])),
        idempotency_key=str(row["idempotency_key"]),
        status=TaskStatus(str(row["status"])),
        priority=int(row["priority"]),
        attempt_count=int(row["attempt_count"]),
        max_attempts=int(row["max_attempts"]),
        next_attempt_at=row["next_attempt_at"],
        timeout_seconds=int(row["timeout_seconds"]),
        lease_owner=str(row["lease_owner"]) if row["lease_owner"] is not None else None,
        lease_expires_at=row["lease_expires_at"],
        correlation_id=str(row["correlation_id"]),
        related_entity_type=(
            str(row["related_entity_type"])
            if row["related_entity_type"] is not None
            else None
        ),
        related_entity_id=(
            str(row["related_entity_id"])
            if row["related_entity_id"] is not None
            else None
        ),
        course_id=str(row["course_id"]) if row["course_id"] is not None else None,
        failure_code=str(row["failure_code"]) if row["failure_code"] is not None else None,
        metadata=metadata,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
        failed_at=row["failed_at"],
        deadline_at=row.get("deadline_at"),
        failure_generation=int(row.get("failure_generation") or 0),
        created_by_user_id=(str(row["created_by_user_id"]) if row.get("created_by_user_id") is not None else None),
        cancel_requested_at=row.get("cancel_requested_at"),
        cancel_requested_by_user_id=(str(row["cancel_requested_by_user_id"]) if row.get("cancel_requested_by_user_id") is not None else None),
        progress_current=(int(row["progress_current"]) if row.get("progress_current") is not None else None),
        progress_total=(int(row["progress_total"]) if row.get("progress_total") is not None else None),
        progress_unit=(str(row["progress_unit"]) if row.get("progress_unit") is not None else None),
        failure_recoverable=bool(row.get("failure_recoverable", False)),
        execution_generation=int(row.get("execution_generation") or 0),
        lease_token=(str(row["lease_token"]) if row.get("lease_token") is not None else None),
        result_kind=(TaskResultKind(str(row["result_kind"])) if row.get("result_kind") is not None else None),
        result_reference=(str(row["result_reference"]) if row.get("result_reference") is not None else None),
    )
