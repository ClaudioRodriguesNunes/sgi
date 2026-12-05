-- OV2-06: observable report jobs, stable snapshots and temporary CSV exports.

ALTER TABLE sgi_task_queue DROP CONSTRAINT IF EXISTS sgi_task_queue_type_check;
ALTER TABLE sgi_task_queue
    ADD CONSTRAINT sgi_task_queue_type_check CHECK (task_type IN (
        'DELIVER_INTERNAL_NOTIFICATION',
        'GENERATE_REPORT_SNAPSHOT',
        'GENERATE_REPORT_CSV'
    ));

ALTER TABLE sgi_task_queue
    ADD COLUMN IF NOT EXISTS created_by_user_id TEXT
        REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    ADD COLUMN IF NOT EXISTS cancel_requested_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS cancel_requested_by_user_id TEXT
        REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    ADD COLUMN IF NOT EXISTS progress_current BIGINT,
    ADD COLUMN IF NOT EXISTS progress_total BIGINT,
    ADD COLUMN IF NOT EXISTS progress_unit TEXT,
    ADD COLUMN IF NOT EXISTS failure_recoverable BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS execution_generation INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS lease_token TEXT,
    ADD COLUMN IF NOT EXISTS result_kind TEXT,
    ADD COLUMN IF NOT EXISTS result_reference TEXT;

UPDATE sgi_task_queue
SET lease_token = 'legacy-' || task_id
WHERE status = 'RUNNING' AND lease_token IS NULL;

UPDATE sgi_task_queue AS task
SET failure_recoverable = TRUE
WHERE task.task_type = 'DELIVER_INTERNAL_NOTIFICATION'
  AND task.status = 'FAILED_FINAL'
  AND EXISTS (
      SELECT 1
      FROM sgi_notification_outbox AS outbox
      WHERE outbox.outbox_id = task.metadata->>'outbox_id'
        AND outbox.status <> 'DELIVERED'
  );

ALTER TABLE sgi_task_queue
    ADD CONSTRAINT sgi_task_queue_creator_required_check CHECK (
        task_type = 'DELIVER_INTERNAL_NOTIFICATION' OR created_by_user_id IS NOT NULL
    ),
    ADD CONSTRAINT sgi_task_queue_cancel_pair_check CHECK (
        (cancel_requested_at IS NULL) = (cancel_requested_by_user_id IS NULL)
    ),
    ADD CONSTRAINT sgi_task_queue_progress_check CHECK (
        (progress_current IS NULL OR progress_current >= 0)
        AND (progress_total IS NULL OR progress_total >= 0)
        AND (progress_current IS NULL OR progress_total IS NULL OR progress_current <= progress_total)
        AND (progress_unit IS NULL OR progress_unit = 'ROWS')
    ),
    ADD CONSTRAINT sgi_task_queue_generation_check CHECK (execution_generation >= 0),
    ADD CONSTRAINT sgi_task_queue_lease_token_check CHECK (
        status <> 'RUNNING' OR (lease_owner IS NOT NULL AND lease_token IS NOT NULL)
    ),
    ADD CONSTRAINT sgi_task_queue_result_kind_check CHECK (
        result_kind IS NULL OR result_kind IN ('REPORT_SNAPSHOT', 'CSV_EXPORT')
    ),
    ADD CONSTRAINT sgi_task_queue_result_pair_check CHECK (
        (result_kind IS NULL) = (result_reference IS NULL)
        AND (status = 'SUCCEEDED' OR result_kind IS NULL)
    );

CREATE INDEX IF NOT EXISTS sgi_task_queue_creator_idx
ON sgi_task_queue (created_by_user_id, created_at DESC)
WHERE created_by_user_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS sgi_task_queue_result_idx
ON sgi_task_queue (result_kind, result_reference)
WHERE result_reference IS NOT NULL;

CREATE TABLE sgi_report_executions (
    execution_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL UNIQUE REFERENCES sgi_task_queue(task_id) ON DELETE RESTRICT,
    requested_by_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    report_type TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    client_idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    normalized_filters JSONB NOT NULL,
    filters_digest TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    order_definition JSONB NOT NULL,
    reference_at TIMESTAMPTZ NOT NULL,
    snapshot_version TEXT NOT NULL,
    row_count BIGINT,
    result_metadata JSONB,
    created_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    CONSTRAINT sgi_report_executions_type_check CHECK (report_type IN (
        'PENDING_VALIDATION', 'AWAITING_IDUFF', 'REJECTED_CERTIFICATES',
        'STUDENT_HOURS_SCOPED', 'LOW_WORKLOAD_STUDENTS', 'HOURS_BY_CATEGORY'
    )),
    CONSTRAINT sgi_report_executions_schema_check CHECK (char_length(schema_version) BETWEEN 1 AND 40),
    CONSTRAINT sgi_report_executions_key_check CHECK (char_length(client_idempotency_key) BETWEEN 8 AND 200),
    CONSTRAINT sgi_report_executions_digest_check CHECK (
        request_fingerprint ~ '^[0-9a-f]{64}$' AND filters_digest ~ '^[0-9a-f]{64}$'
        AND scope_digest ~ '^[0-9a-f]{64}$'
    ),
    CONSTRAINT sgi_report_executions_filters_check CHECK (jsonb_typeof(normalized_filters) = 'object'),
    CONSTRAINT sgi_report_executions_order_check CHECK (jsonb_typeof(order_definition) = 'array'),
    CONSTRAINT sgi_report_executions_metadata_check CHECK (
        result_metadata IS NULL OR jsonb_typeof(result_metadata) = 'object'
    ),
    CONSTRAINT sgi_report_executions_completion_check CHECK (
        (completed_at IS NULL AND row_count IS NULL) OR
        (completed_at IS NOT NULL AND row_count IS NOT NULL AND row_count >= 0 AND result_metadata IS NOT NULL)
    ),
    UNIQUE (requested_by_user_id, client_idempotency_key)
);

CREATE TABLE sgi_report_execution_courses (
    execution_id TEXT NOT NULL REFERENCES sgi_report_executions(execution_id) ON DELETE RESTRICT,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    PRIMARY KEY (execution_id, course_id)
);

CREATE TABLE sgi_report_snapshot_chunks (
    execution_id TEXT NOT NULL REFERENCES sgi_report_executions(execution_id) ON DELETE RESTRICT,
    execution_generation INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    first_row_offset BIGINT NOT NULL,
    row_count INTEGER NOT NULL,
    object_reference TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (execution_id, execution_generation, chunk_index),
    CONSTRAINT sgi_report_snapshot_chunks_values_check CHECK (
        execution_generation >= 0 AND chunk_index >= 0 AND first_row_offset >= 0
        AND row_count BETWEEN 0 AND 100 AND size_bytes >= 0
        AND sha256 ~ '^[0-9a-f]{64}$'
        AND char_length(object_reference) BETWEEN 1 AND 160
    )
);

CREATE INDEX sgi_report_snapshot_chunks_offset_idx
ON sgi_report_snapshot_chunks (execution_id, execution_generation, first_row_offset);

CREATE TABLE sgi_report_exports (
    export_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL UNIQUE REFERENCES sgi_task_queue(task_id) ON DELETE RESTRICT,
    requested_by_user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    report_type TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    sanitization_version TEXT NOT NULL,
    client_idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    normalized_filters JSONB NOT NULL,
    filters_digest TEXT NOT NULL,
    scope_digest TEXT NOT NULL,
    order_definition JSONB NOT NULL,
    reference_at TIMESTAMPTZ NOT NULL,
    logical_filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    object_reference TEXT,
    sha256 TEXT,
    size_bytes BIGINT,
    row_count BIGINT,
    created_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    discarded_at TIMESTAMPTZ,
    CONSTRAINT sgi_report_exports_type_check CHECK (report_type IN (
        'PENDING_VALIDATION', 'AWAITING_IDUFF', 'REJECTED_CERTIFICATES',
        'STUDENT_HOURS_SCOPED', 'LOW_WORKLOAD_STUDENTS', 'HOURS_BY_CATEGORY'
    )),
    CONSTRAINT sgi_report_exports_key_check CHECK (char_length(client_idempotency_key) BETWEEN 8 AND 200),
    CONSTRAINT sgi_report_exports_digest_check CHECK (
        request_fingerprint ~ '^[0-9a-f]{64}$' AND filters_digest ~ '^[0-9a-f]{64}$'
        AND scope_digest ~ '^[0-9a-f]{64}$' AND (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$')
    ),
    CONSTRAINT sgi_report_exports_filters_check CHECK (jsonb_typeof(normalized_filters) = 'object'),
    CONSTRAINT sgi_report_exports_order_check CHECK (jsonb_typeof(order_definition) = 'array'),
    CONSTRAINT sgi_report_exports_versions_check CHECK (
        char_length(schema_version) BETWEEN 1 AND 40 AND sanitization_version = 'csv-formula-v1'
    ),
    CONSTRAINT sgi_report_exports_content_check CHECK (
        content_type = 'text/csv; charset=utf-8' AND logical_filename ~ '^[a-z0-9-]+-[0-9]{8}T[0-9]{6}Z\.csv$'
    ),
    CONSTRAINT sgi_report_exports_completion_check CHECK (
        (completed_at IS NULL AND expires_at IS NULL AND object_reference IS NULL
            AND sha256 IS NULL AND size_bytes IS NULL AND row_count IS NULL)
        OR
        (completed_at IS NOT NULL AND expires_at = completed_at + INTERVAL '24 hours'
            AND object_reference IS NOT NULL AND sha256 IS NOT NULL
            AND size_bytes >= 0 AND row_count >= 0)
    ),
    UNIQUE (requested_by_user_id, client_idempotency_key)
);

CREATE TABLE sgi_report_export_courses (
    export_id TEXT NOT NULL REFERENCES sgi_report_exports(export_id) ON DELETE RESTRICT,
    course_id TEXT NOT NULL REFERENCES sgi_courses(course_id) ON DELETE RESTRICT,
    PRIMARY KEY (export_id, course_id)
);

CREATE INDEX sgi_report_executions_creator_idx
ON sgi_report_executions (requested_by_user_id, created_at DESC);
CREATE INDEX sgi_report_execution_courses_course_idx
ON sgi_report_execution_courses (course_id, execution_id);
CREATE INDEX sgi_report_exports_creator_idx
ON sgi_report_exports (requested_by_user_id, created_at DESC);
CREATE INDEX sgi_report_export_courses_course_idx
ON sgi_report_export_courses (course_id, export_id);
CREATE INDEX sgi_report_exports_expiry_idx
ON sgi_report_exports (expires_at)
WHERE discarded_at IS NULL;
