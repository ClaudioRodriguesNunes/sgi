-- OV2-07: dashboard snapshots are persistent results, never CSV exports.

ALTER TABLE sgi_report_executions
    DROP CONSTRAINT IF EXISTS sgi_report_executions_type_check;

ALTER TABLE sgi_report_executions
    ADD CONSTRAINT sgi_report_executions_type_check CHECK (report_type IN (
        'PENDING_VALIDATION', 'AWAITING_IDUFF', 'REJECTED_CERTIFICATES',
        'STUDENT_HOURS_SCOPED', 'LOW_WORKLOAD_STUDENTS', 'HOURS_BY_CATEGORY',
        'VALIDATOR_DASHBOARD', 'ADMIN_DASHBOARD'
    ));

-- Intentionally do not change sgi_report_exports_type_check. Dashboard
-- snapshots are not exportable and must remain rejected by the database.
