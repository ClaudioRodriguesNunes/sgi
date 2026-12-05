from __future__ import annotations

import psycopg
from psycopg.rows import dict_row

from backend.app.domain.notifications import (
    NotificationChannel,
    NotificationEvent,
    NotificationEventType,
)


class PostgresNotificationRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def save_notification_event(
        self,
        event: NotificationEvent,
    ) -> NotificationEvent:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            persisted_event = self.save_notification_event_in_transaction(
                event,
                connection,
            )
            connection.commit()
        return persisted_event

    def save_notification_event_in_transaction(
        self,
        event: NotificationEvent,
        connection: psycopg.Connection[dict[str, object]],
    ) -> NotificationEvent:
        query = """
        INSERT INTO sgi_notification_events (
            notification_id,
            recipient_user_id,
            event_type,
            channel,
            title,
            message,
            related_entity_type,
            related_entity_id,
            event_reason,
            academic_state,
            operational_state,
            revision_id,
            course_id,
            created_at
        ) VALUES (
            %(notification_id)s,
            %(recipient_user_id)s,
            %(event_type)s,
            %(channel)s,
            %(title)s,
            %(message)s,
            %(related_entity_type)s,
            %(related_entity_id)s,
            %(event_reason)s,
            %(academic_state)s,
            %(operational_state)s,
            %(revision_id)s,
            %(course_id)s,
            %(created_at)s
        )
        ON CONFLICT (notification_id) DO UPDATE
        SET notification_id = EXCLUDED.notification_id
        RETURNING
            notification_id,
            recipient_user_id,
            event_type,
            channel,
            title,
            message,
            related_entity_type,
            related_entity_id,
            event_reason,
            academic_state,
            operational_state,
            revision_id,
            course_id,
            created_at
        """

        with connection.cursor() as cursor:
            cursor.execute(
                query,
                {
                    "notification_id": event.notification_id,
                    "recipient_user_id": event.recipient_user_id,
                    "event_type": event.event_type.value,
                    "channel": event.channel.value,
                    "title": event.title,
                    "message": event.message,
                    "related_entity_type": event.related_entity_type,
                    "related_entity_id": event.related_entity_id,
                    "event_reason": event.event_reason,
                    "academic_state": event.academic_state,
                    "operational_state": event.operational_state,
                    "revision_id": event.revision_id,
                    "course_id": event.course_id,
                    "created_at": event.created_at,
                },
            )
            row = cursor.fetchone()

        if row is None:
            raise RuntimeError("Failed to persist the SGI notification event.")
        return self._notification_event_from_record(row)

    def list_notification_events_by_recipient(
        self,
        recipient_user_id: str,
        *,
        course_ids: tuple[str, ...] | None = None,
        event_types: frozenset[NotificationEventType] | None = None,
    ) -> list[NotificationEvent]:
        where = ["recipient_user_id = %(recipient_user_id)s"]
        params: dict[str, object] = {"recipient_user_id": recipient_user_id}
        if course_ids is not None:
            if not course_ids:
                return []
            where.append("course_id = ANY(%(course_ids)s)")
            params["course_ids"] = list(course_ids)
        if event_types is not None:
            if not event_types:
                return []
            where.append("event_type = ANY(%(event_types)s)")
            params["event_types"] = [event_type.value for event_type in event_types]
        query = """
        SELECT
            notification_id,
            recipient_user_id,
            event_type,
            channel,
            title,
            message,
            related_entity_type,
            related_entity_id,
            event_reason,
            academic_state,
            operational_state,
            revision_id,
            course_id,
            created_at
        FROM sgi_notification_events
        WHERE """ + " AND ".join(where) + """
        ORDER BY created_at DESC, notification_id DESC
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, params)
                rows = cursor.fetchall()

        return [self._notification_event_from_record(row) for row in rows]

    def _notification_event_from_record(
        self,
        row: dict[str, object],
    ) -> NotificationEvent:
        return NotificationEvent(
            notification_id=str(row["notification_id"]),
            recipient_user_id=str(row["recipient_user_id"]),
            event_type=NotificationEventType(str(row["event_type"])),
            channel=NotificationChannel(str(row["channel"])),
            title=str(row["title"]),
            message=str(row["message"]),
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
            created_at=row["created_at"],
            event_reason=(str(row["event_reason"]) if row.get("event_reason") is not None else None),
            academic_state=(str(row["academic_state"]) if row.get("academic_state") is not None else None),
            operational_state=(str(row["operational_state"]) if row.get("operational_state") is not None else None),
            revision_id=(str(row["revision_id"]) if row.get("revision_id") is not None else None),
            course_id=(str(row["course_id"]) if row.get("course_id") is not None else None),
        )
