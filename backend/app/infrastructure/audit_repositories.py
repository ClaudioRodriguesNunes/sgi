from __future__ import annotations

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from typing import Protocol

from backend.app.domain.audit import AuditActor, AuditActorKind, AuditEvent


class TransactionalAuditEventWriter(Protocol):
    def append_event_in_transaction(
        self,
        event: AuditEvent,
        connection: Connection[dict[str, object]],
    ) -> AuditEvent:
        """Append an event using a caller-owned PostgreSQL transaction."""


class PostgresAuditEventRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def append_event(self, event: AuditEvent) -> AuditEvent:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            persisted_event = self.append_event_in_transaction(event, connection)
            connection.commit()
        return persisted_event

    def append_event_in_transaction(
        self,
        event: AuditEvent,
        connection: Connection[dict[str, object]],
    ) -> AuditEvent:
        """Append using a caller-owned PostgreSQL transaction."""
        query = """
        INSERT INTO sgi_audit_events (
            event_id,
            actor_kind,
            actor_user_id,
            occurred_at,
            action_type,
            detail,
            entity_type,
            entity_id,
            course_id,
            result,
            correlation_id
        ) VALUES (
            %(event_id)s,
            %(actor_kind)s,
            %(actor_user_id)s,
            %(occurred_at)s,
            %(action_type)s,
            %(detail)s,
            %(entity_type)s,
            %(entity_id)s,
            %(course_id)s,
            %(result)s,
            %(correlation_id)s
        )
        RETURNING
            event_id,
            actor_kind,
            actor_user_id,
            occurred_at,
            action_type,
            detail,
            entity_type,
            entity_id,
            course_id,
            result,
            correlation_id
        """

        with connection.cursor() as cursor:
            cursor.execute(
                query,
                {
                    "event_id": event.event_id,
                    "actor_kind": event.actor.kind.value,
                    "actor_user_id": event.actor.user_id,
                    "occurred_at": event.occurred_at,
                    "action_type": event.action_type,
                    "detail": event.detail,
                    "entity_type": event.entity_type,
                    "entity_id": event.entity_id,
                    "course_id": event.course_id,
                    "result": event.result,
                    "correlation_id": event.correlation_id,
                },
            )
            row = cursor.fetchone()

        if row is None:
            raise RuntimeError("Failed to persist the SGI audit event.")
        return self._audit_event_from_record(row)

    def get_event(self, event_id: str) -> AuditEvent | None:
        query = """
        SELECT
            event_id,
            actor_kind,
            actor_user_id,
            occurred_at,
            action_type,
            detail,
            entity_type,
            entity_id,
            course_id,
            result,
            correlation_id
        FROM sgi_audit_events
        WHERE event_id = %(event_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"event_id": event_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._audit_event_from_record(row)

    def is_course_in_current_validator_scope(
        self, *, user_id: str, course_id: str | None
    ) -> bool:
        if not isinstance(course_id, str) or not course_id.strip():
            return False
        with psycopg.connect(self._dsn) as connection:
            row = connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM sgi_validator_courses AS assignment
                    JOIN sgi_courses AS course
                      ON course.course_id = assignment.course_id
                     AND course.active = TRUE
                    WHERE assignment.user_id = %s
                      AND assignment.course_id = %s
                      AND assignment.active = TRUE
                      AND assignment.valid_from <= NOW()
                      AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
                ) AS allowed
                """,
                (user_id, course_id),
            ).fetchone()
        return bool(row and row[0])

    def _audit_event_from_record(self, row: dict[str, object]) -> AuditEvent:
        actor_kind = AuditActorKind(str(row["actor_kind"]))
        actor = (
            AuditActor.user(str(row["actor_user_id"]))
            if actor_kind is AuditActorKind.USER
            else AuditActor.system()
        )
        return AuditEvent(
            event_id=str(row["event_id"]),
            actor=actor,
            occurred_at=row["occurred_at"],
            action_type=str(row["action_type"]),
            detail=str(row["detail"]),
            entity_type=(
                str(row["entity_type"]) if row.get("entity_type") is not None else None
            ),
            entity_id=str(row["entity_id"]) if row.get("entity_id") is not None else None,
            course_id=str(row["course_id"]) if row.get("course_id") is not None else None,
            result=str(row["result"]) if row.get("result") is not None else None,
            correlation_id=(
                str(row["correlation_id"])
                if row.get("correlation_id") is not None
                else None
            ),
        )
