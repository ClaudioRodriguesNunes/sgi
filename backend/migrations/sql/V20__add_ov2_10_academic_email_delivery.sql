-- OV2-10: complementary academic email delivery over the durable outbox.
-- The internal notification remains the official channel. This migration only
-- adds the complementary channel and the bounded task deadline required by
-- the approved operational policy.

ALTER TABLE sgi_notification_outbox
    DROP CONSTRAINT IF EXISTS sgi_notification_outbox_channel_check;

ALTER TABLE sgi_notification_outbox
    ADD CONSTRAINT sgi_notification_outbox_channel_check
    CHECK (channel IN ('INTERNAL', 'EMAIL'));

ALTER TABLE sgi_task_queue
    DROP CONSTRAINT IF EXISTS sgi_task_queue_type_check;

ALTER TABLE sgi_task_queue
    ADD CONSTRAINT sgi_task_queue_type_check CHECK (task_type IN (
        'DELIVER_INTERNAL_NOTIFICATION',
        'DELIVER_ACADEMIC_EMAIL',
        'GENERATE_REPORT_SNAPSHOT',
        'GENERATE_REPORT_CSV'
    ));

ALTER TABLE sgi_task_queue
    ADD COLUMN IF NOT EXISTS deadline_at TIMESTAMPTZ;

ALTER TABLE sgi_task_queue
    ADD CONSTRAINT sgi_task_queue_deadline_check CHECK (
        deadline_at IS NULL OR deadline_at >= created_at
    );

CREATE INDEX IF NOT EXISTS sgi_task_queue_deadline_idx
ON sgi_task_queue (deadline_at)
WHERE deadline_at IS NOT NULL;
