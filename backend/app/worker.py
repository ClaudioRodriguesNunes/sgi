from __future__ import annotations

import argparse
import time
from uuid import uuid4

from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.notification_repositories import PostgresNotificationRepository
from backend.app.infrastructure.operations_repositories import PostgresOperationalRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.infrastructure.artifact_storage import LocalArtifactStorage
from backend.app.infrastructure.settings import (
    get_database_dsn,
    get_report_artifact_dir,
    get_academic_smtp_settings,
    get_identity_environment_id,
    get_identity_origin_secret,
    get_identity_release_id,
    get_identity_smtp_settings,
    get_identity_trusted_proxies,
    is_local_environment,
)
from backend.app.services.academic_email import (
    AcademicEmailSender,
    GateBlockedAcademicEmailSender,
    SmtpAcademicEmailSender,
)
from backend.app.services.academic_reports import AcademicReportsRepository
from backend.app.services.academic_dashboards import AcademicDashboardService
from backend.app.services.audit import AuditService
from backend.app.services.operations import OperationalService
from backend.app.services.report_jobs import ReportJobService
from backend.app.services.identity_confirmation import (
    IdentityConfirmationService,
    InMemoryIdentityConfirmationSender,
    SmtpIdentityConfirmationSender,
)


def build_worker_service(
    database_dsn: str | None = None,
    *,
    academic_email_sender: AcademicEmailSender | None = None,
    academic_identity_resolver: IdentityConfirmationService | None = None,
) -> OperationalService:
    dsn = database_dsn or get_database_dsn()
    audit_repository = PostgresAuditEventRepository(dsn)
    audit_service = AuditService(audit_repository)
    reports_repository = AcademicReportsRepository(dsn)
    dashboard_service = AcademicDashboardService(
        dsn,
        reports_repository,
        audit_service,
    )
    report_jobs = ReportJobService(
        dsn,
        reports_repository,
        PostgresUserAccountRepository(dsn, audit_event_writer=audit_repository),
        LocalArtifactStorage(get_report_artifact_dir()),
        audit_service,
        dashboard_service,
    )
    resolved_academic_sender = academic_email_sender
    if resolved_academic_sender is None:
        academic_smtp_settings = get_academic_smtp_settings()
        resolved_academic_sender = (
            SmtpAcademicEmailSender(**academic_smtp_settings)
            if academic_smtp_settings is not None
            else GateBlockedAcademicEmailSender()
        )
    return OperationalService(
        PostgresOperationalRepository(dsn),
        notification_repository=PostgresNotificationRepository(dsn),
        academic_email_sender=resolved_academic_sender,
        academic_identity_resolver=academic_identity_resolver,
        report_task_executor=report_jobs,
        audit_service=audit_service,
    )


def build_identity_worker_service(database_dsn: str | None = None) -> IdentityConfirmationService:
    dsn = database_dsn or get_database_dsn()
    settings = get_identity_smtp_settings()
    if settings is not None:
        sender = SmtpIdentityConfirmationSender(**settings)
    elif is_local_environment():
        sender = InMemoryIdentityConfirmationSender()
    else:
        raise RuntimeError("Identity SMTP must be configured for the worker.")
    return IdentityConfirmationService(
        dsn,
        sender,
        environment_id=get_identity_environment_id(),
        release_identity=get_identity_release_id(),
        origin_secret=get_identity_origin_secret(),
        trusted_proxy_addresses=get_identity_trusted_proxies(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="SGI durable task worker.")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--sleep-seconds", type=float, default=5.0)
    parser.add_argument("--worker-id", default=f"sgi-worker-{uuid4()}")
    args = parser.parse_args()

    identity_service = build_identity_worker_service()
    service = build_worker_service(academic_identity_resolver=identity_service)
    while True:
        service.run_worker_cycle(worker_id=args.worker_id)
        identity_service.process_due_deliveries()
        if args.once:
            return 0
        time.sleep(args.sleep_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
