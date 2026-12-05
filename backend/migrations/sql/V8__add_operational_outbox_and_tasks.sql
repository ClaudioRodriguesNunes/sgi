-- OV1-06: observability metadata, durable notification outbox and task queue.

ALTER TABLE sgi_audit_events
    ADD COLUMN IF NOT EXISTS entity_type TEXT;
ALTER TABLE sgi_audit_events
    ADD COLUMN IF NOT EXISTS entity_id TEXT;
ALTER TABLE sgi_audit_events
    ADD COLUMN IF NOT EXISTS course_id TEXT;
ALTER TABLE sgi_audit_events
    ADD COLUMN IF NOT EXISTS result TEXT;
ALTER TABLE sgi_audit_events
    ADD COLUMN IF NOT EXISTS correlation_id TEXT;

ALTER TABLE sgi_audit_events
    ADD CONSTRAINT sgi_audit_events_entity_type_check
    CHECK (entity_type IS NULL OR (char_length(entity_type) BETWEEN 1 AND 80));
ALTER TABLE sgi_audit_events
    ADD CONSTRAINT sgi_audit_events_entity_id_check
    CHECK (entity_id IS NULL OR (char_length(entity_id) BETWEEN 1 AND 120));
ALTER TABLE sgi_audit_events
    ADD CONSTRAINT sgi_audit_events_course_id_check
    CHECK (course_id IS NULL OR (char_length(course_id) BETWEEN 1 AND 120));
ALTER TABLE sgi_audit_events
    ADD CONSTRAINT sgi_audit_events_result_check
    CHECK (result IS NULL OR (char_length(result) BETWEEN 1 AND 80));
ALTER TABLE sgi_audit_events
    ADD CONSTRAINT sgi_audit_events_correlation_id_check
    CHECK (correlation_id IS NULL OR (char_length(correlation_id) BETWEEN 1 AND 120));

CREATE INDEX IF NOT EXISTS sgi_audit_events_correlation_idx
ON sgi_audit_events (correlation_id)
WHERE correlation_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS sgi_notification_outbox (
    outbox_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    related_entity_type TEXT NOT NULL,
    related_entity_id TEXT NOT NULL,
    course_id TEXT REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    recipient_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ,
    last_error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_notification_outbox_event_type_check
        CHECK (event_type IN (
            'CERTIFICATE_SUBMITTED',
            'DOCENTE_STATUS_CHANGED',
            'INSTITUTIONAL_STATUS_CHANGED',
            'CERTIFICATE_REFUSED',
            'WORKLOAD_ALERT'
        )),
    CONSTRAINT sgi_notification_outbox_channel_check
        CHECK (channel IN ('INTERNAL')),
    CONSTRAINT sgi_notification_outbox_status_check
        CHECK (status IN ('PENDING', 'TASK_CREATED', 'DELIVERED', 'FAILED')),
    CONSTRAINT sgi_notification_outbox_attempt_count_check
        CHECK (attempt_count >= 0),
    CONSTRAINT sgi_notification_outbox_title_check
        CHECK (char_length(title) BETWEEN 2 AND 120),
    CONSTRAINT sgi_notification_outbox_message_check
        CHECK (char_length(message) BETWEEN 2 AND 500),
    CONSTRAINT sgi_notification_outbox_entity_type_check
        CHECK (char_length(related_entity_type) BETWEEN 1 AND 80),
    CONSTRAINT sgi_notification_outbox_entity_id_check
        CHECK (char_length(related_entity_id) BETWEEN 1 AND 120),
    CONSTRAINT sgi_notification_outbox_idempotency_check
        CHECK (char_length(idempotency_key) BETWEEN 1 AND 120),
    CONSTRAINT sgi_notification_outbox_correlation_check
        CHECK (char_length(correlation_id) BETWEEN 1 AND 120),
    CONSTRAINT sgi_notification_outbox_error_check
        CHECK (last_error_code IS NULL OR char_length(last_error_code) BETWEEN 1 AND 80)
);

CREATE UNIQUE INDEX IF NOT EXISTS sgi_notification_outbox_idempotency_unique
ON sgi_notification_outbox (idempotency_key);

CREATE INDEX IF NOT EXISTS sgi_notification_outbox_status_due_idx
ON sgi_notification_outbox (status, next_attempt_at, created_at);

CREATE TABLE IF NOT EXISTS sgi_task_queue (
    task_id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    next_attempt_at TIMESTAMPTZ NOT NULL,
    timeout_seconds INTEGER NOT NULL,
    lease_owner TEXT,
    lease_expires_at TIMESTAMPTZ,
    correlation_id TEXT NOT NULL,
    related_entity_type TEXT,
    related_entity_id TEXT,
    course_id TEXT REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    failure_code TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    failed_at TIMESTAMPTZ,
    CONSTRAINT sgi_task_queue_type_check
        CHECK (task_type IN ('DELIVER_INTERNAL_NOTIFICATION')),
    CONSTRAINT sgi_task_queue_status_check
        CHECK (status IN (
            'PENDING',
            'RUNNING',
            'SUCCEEDED',
            'RETRY_SCHEDULED',
            'FAILED_FINAL',
            'CANCELLED'
        )),
    CONSTRAINT sgi_task_queue_attempt_count_check
        CHECK (attempt_count >= 0),
    CONSTRAINT sgi_task_queue_max_attempts_check
        CHECK (max_attempts >= 1 AND max_attempts <= 25),
    CONSTRAINT sgi_task_queue_timeout_check
        CHECK (timeout_seconds >= 1 AND timeout_seconds <= 3600),
    CONSTRAINT sgi_task_queue_idempotency_check
        CHECK (char_length(idempotency_key) BETWEEN 1 AND 120),
    CONSTRAINT sgi_task_queue_correlation_check
        CHECK (char_length(correlation_id) BETWEEN 1 AND 120),
    CONSTRAINT sgi_task_queue_entity_type_check
        CHECK (related_entity_type IS NULL OR char_length(related_entity_type) BETWEEN 1 AND 80),
    CONSTRAINT sgi_task_queue_entity_id_check
        CHECK (related_entity_id IS NULL OR char_length(related_entity_id) BETWEEN 1 AND 120),
    CONSTRAINT sgi_task_queue_failure_code_check
        CHECK (failure_code IS NULL OR char_length(failure_code) BETWEEN 1 AND 80),
    CONSTRAINT sgi_task_queue_metadata_object_check
        CHECK (jsonb_typeof(metadata) = 'object')
);

CREATE UNIQUE INDEX IF NOT EXISTS sgi_task_queue_idempotency_unique
ON sgi_task_queue (idempotency_key);

CREATE INDEX IF NOT EXISTS sgi_task_queue_claim_idx
ON sgi_task_queue (status, next_attempt_at, priority, created_at);

CREATE INDEX IF NOT EXISTS sgi_task_queue_lease_idx
ON sgi_task_queue (lease_expires_at)
WHERE lease_expires_at IS NOT NULL;
