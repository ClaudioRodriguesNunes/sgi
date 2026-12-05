-- OV2-08: advanced asynchronous analysis report types.

ALTER TABLE sgi_report_executions
    DROP CONSTRAINT IF EXISTS sgi_report_executions_type_check;

ALTER TABLE sgi_report_executions
    ADD CONSTRAINT sgi_report_executions_type_check CHECK (report_type IN (
        'PENDING_VALIDATION', 'AWAITING_IDUFF', 'REJECTED_CERTIFICATES',
        'STUDENT_HOURS_SCOPED', 'LOW_WORKLOAD_STUDENTS', 'HOURS_BY_CATEGORY',
        'VALIDATOR_DASHBOARD', 'ADMIN_DASHBOARD',
        'DIST_REFERENCE_SEMESTER', 'PROJECT_HOURS', 'SCHOLARSHIP_HOURS'
    ));

ALTER TABLE sgi_report_exports
    DROP CONSTRAINT IF EXISTS sgi_report_exports_type_check;

ALTER TABLE sgi_report_exports
    ADD CONSTRAINT sgi_report_exports_type_check CHECK (report_type IN (
        'PENDING_VALIDATION', 'AWAITING_IDUFF', 'REJECTED_CERTIFICATES',
        'STUDENT_HOURS_SCOPED', 'LOW_WORKLOAD_STUDENTS', 'HOURS_BY_CATEGORY',
        'DIST_REFERENCE_SEMESTER', 'PROJECT_HOURS', 'SCHOLARSHIP_HOURS'
    ));
