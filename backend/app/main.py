from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from starlette.responses import JSONResponse

from backend.app.api.accounts import router as accounts_router
from backend.app.api.academic import router as academic_router
from backend.app.api.submissions import (
    MAX_COMPLEMENT_BODY_BYTES,
    router as submissions_router,
)
from backend.app.api.academic_reports import router as academic_reports_router
from backend.app.api.academic_dashboards import router as academic_dashboards_router
from backend.app.api.report_jobs import router as report_jobs_router
from backend.app.api.auth import router as auth_router
from backend.app.api.operational import router as operational_router
from backend.app.infrastructure.academic_repositories import PostgresAcademicRepository
from backend.app.infrastructure.academic_binding_repositories import (
    PostgresAcademicBindingRepository,
)
from backend.app.infrastructure.submission_repositories import PostgresSubmissionRepository
from backend.app.infrastructure.academic_catalog_repositories import (
    PostgresAcademicCatalogRepository,
)
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.evidence_storage import LocalEvidenceStorage
from backend.app.infrastructure.artifact_storage import LocalArtifactStorage
from backend.app.infrastructure.notification_repositories import (
    PostgresNotificationRepository,
)
from backend.app.infrastructure.operations_repositories import PostgresOperationalRepository
from backend.app.infrastructure.privilege_repositories import (
    PostgresPrivilegeAdministrationRepository,
)
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.infrastructure.settings import (
    get_database_dsn,
    get_database_schema,
    get_password_recovery_public_base_url,
    get_password_recovery_token_ttl_seconds,
    get_session_cookie_secure,
    get_session_secret,
    get_smtp_settings,
    get_certificate_upload_dir,
    get_certificate_upload_max_bytes,
    get_certificate_upload_read_timeout_seconds,
    get_certificate_ocr_settings,
    get_report_artifact_dir,
    get_identity_environment_id,
    get_identity_origin_secret,
    get_identity_release_id,
    get_identity_smtp_settings,
    get_identity_trusted_proxies,
    get_academic_smtp_settings,
    is_local_environment,
)
from backend.migrations.schema_guard import assert_schema_current
from backend.app.domain.authorization import Capability
from backend.app.domain.certificates import CERTIFICATE_FILE_MAX_BYTES
from backend.app.services.authentication import LocalAuthenticationService
from backend.app.services.academic_profile import AcademicProfileService
from backend.app.services.academic_binding import AcademicBindingService
from backend.app.services.submissions import AcademicSubmissionService
from backend.app.services.academic_catalog import AcademicCatalogService
from backend.app.services.academic_rule_versions import AcademicRuleVersionService
from backend.app.services.academic_activity_catalog import AcademicActivityCatalogService
from backend.app.services.audit import AuditService
from backend.app.services.certificate_metadata import CertificateMetadataService
from backend.app.services.certificate_ocr import build_certificate_ocr
from backend.app.services.curricular_context import CurricularContextService
from backend.app.services.local_identity import LocalIdentityService
from backend.app.services.identity_confirmation import (
    IdentityConfirmationSender,
    IdentityConfirmationService,
    InMemoryIdentityConfirmationSender,
    SmtpIdentityConfirmationSender,
)
from backend.app.services.notifications import NotificationService
from backend.app.services.observability import (
    clear_correlation_id,
    new_correlation_id,
    set_correlation_id,
    structured_log,
)
from backend.app.services.operations import OperationalService
from backend.app.services.academic_email import (
    AcademicEmailSender,
    GateBlockedAcademicEmailSender,
    SmtpAcademicEmailSender,
)
from backend.app.services.academic_reports import AcademicReportsRepository
from backend.app.services.academic_dashboards import AcademicDashboardService
from backend.app.services.report_jobs import ReportJobService
from backend.app.services.password_recovery import (
    InMemoryPasswordRecoveryMessageSender,
    PasswordRecoveryMessageSender,
    PasswordRecoveryService,
    SmtpPasswordRecoveryMessageSender,
)
from backend.app.services.privilege_administration import PrivilegeAdministrationService
from backend.app.services.sessions import SignedSessionService
from backend.app.services.validator_scope import ValidatorCourseScopeService


class _ComplementPayloadTooLarge(Exception):
    pass
from backend.app.services.ov2_03 import OV203ComparisonService


def _build_password_recovery_sender() -> PasswordRecoveryMessageSender:
    smtp_settings = get_smtp_settings()
    if smtp_settings is not None:
        return SmtpPasswordRecoveryMessageSender(**smtp_settings)
    if is_local_environment():
        return InMemoryPasswordRecoveryMessageSender()
    raise RuntimeError(
        "Configure SGI_RECOVERY_SMTP_HOST before enabling password recovery outside "
        "local/test environments."
    )


def _build_identity_confirmation_sender() -> IdentityConfirmationSender:
    smtp_settings = get_identity_smtp_settings()
    if smtp_settings is not None:
        return SmtpIdentityConfirmationSender(**smtp_settings)
    if is_local_environment():
        return InMemoryIdentityConfirmationSender()
    raise RuntimeError(
        "Configure SGI_IDENTITY_SMTP_HOST before enabling identity confirmation "
        "outside local/test environments."
    )


def _build_academic_email_sender() -> AcademicEmailSender:
    smtp_settings = get_academic_smtp_settings()
    if smtp_settings is None:
        return GateBlockedAcademicEmailSender()
    return SmtpAcademicEmailSender(**smtp_settings)


def create_app(
    database_dsn: str | None = None,
    session_secret: str | None = None,
    session_ttl_seconds: int | None = None,
    session_cookie_secure: bool | None = None,
    password_recovery_sender: PasswordRecoveryMessageSender | None = None,
    password_recovery_public_base_url: str | None = None,
    password_recovery_token_ttl_seconds: int | None = None,
    identity_confirmation_sender: IdentityConfirmationSender | None = None,
    academic_email_sender: AcademicEmailSender | None = None,
    identity_environment_id: str | None = None,
    identity_release_id: str | None = None,
    certificate_upload_dir: Path | None = None,
    certificate_upload_max_bytes: int | None = None,
    certificate_upload_read_timeout_seconds: float | None = None,
    report_artifact_dir: Path | None = None,
    database_schema: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        resolved_database_dsn = database_dsn or get_database_dsn()
        assert_schema_current(
            resolved_database_dsn,
            schema=database_schema or get_database_schema(),
        )
        audit_repository = PostgresAuditEventRepository(resolved_database_dsn)
        privilege_repository = PostgresPrivilegeAdministrationRepository(
            resolved_database_dsn,
            audit_event_writer=audit_repository,
        )
        operational_repository = PostgresOperationalRepository(resolved_database_dsn)
        repository = PostgresUserAccountRepository(
            resolved_database_dsn,
            audit_event_writer=audit_repository,
        )
        academic_repository = PostgresAcademicRepository(
            resolved_database_dsn,
            audit_event_writer=audit_repository,
            operational_event_writer=operational_repository,
        )
        academic_binding_repository = PostgresAcademicBindingRepository(
            resolved_database_dsn
        )
        submission_repository = PostgresSubmissionRepository(resolved_database_dsn)
        academic_catalog_repository = PostgresAcademicCatalogRepository(
            resolved_database_dsn,
            audit_event_writer=audit_repository,
        )
        notification_repository = PostgresNotificationRepository(resolved_database_dsn)
        recovery_sender = password_recovery_sender or _build_password_recovery_sender()
        confirmation_sender = (
            identity_confirmation_sender or _build_identity_confirmation_sender()
        )
        identity_confirmation_service = IdentityConfirmationService(
            resolved_database_dsn,
            confirmation_sender,
            environment_id=identity_environment_id or get_identity_environment_id(),
            release_identity=identity_release_id or get_identity_release_id(),
            origin_secret=get_identity_origin_secret(),
            trusted_proxy_addresses=get_identity_trusted_proxies(),
        )
        app.state.user_account_repository = repository
        app.state.academic_repository = academic_repository
        app.state.academic_binding_repository = academic_binding_repository
        app.state.academic_catalog_repository = academic_catalog_repository
        app.state.database_dsn = resolved_database_dsn
        app.state.database_schema = database_schema or get_database_schema()
        app.state.audit_repository = audit_repository
        app.state.audit_service = AuditService(repository=audit_repository)
        app.state.privilege_repository = privilege_repository
        app.state.privilege_administration_service = PrivilegeAdministrationService(
            repository=privilege_repository,
            audit_service=app.state.audit_service,
        )
        app.state.operational_repository = operational_repository
        app.state.notification_repository = notification_repository
        app.state.evidence_storage = LocalEvidenceStorage(
            certificate_upload_dir or get_certificate_upload_dir(),
            legacy_path_resolver=academic_repository.get_legacy_certificate_storage_path,
        )
        app.state.artifact_storage = LocalArtifactStorage(
            report_artifact_dir or get_report_artifact_dir()
        )
        reports_repository = AcademicReportsRepository(resolved_database_dsn)
        app.state.academic_dashboard_service = AcademicDashboardService(
            resolved_database_dsn,
            reports_repository,
            app.state.audit_service,
        )
        app.state.report_job_service = ReportJobService(
            resolved_database_dsn,
            reports_repository,
            repository,
            app.state.artifact_storage,
            app.state.audit_service,
            app.state.academic_dashboard_service,
        )
        resolved_upload_max_bytes = (
            certificate_upload_max_bytes
            if certificate_upload_max_bytes is not None
            else get_certificate_upload_max_bytes()
        )
        if resolved_upload_max_bytes != CERTIFICATE_FILE_MAX_BYTES:
            raise RuntimeError("Certificate upload limit must be exactly 2000000 bytes.")
        app.state.certificate_upload_read_timeout_seconds = (
            certificate_upload_read_timeout_seconds
            if certificate_upload_read_timeout_seconds is not None
            else get_certificate_upload_read_timeout_seconds()
        )
        app.state.notification_service = NotificationService(
            repository=notification_repository
        )
        app.state.identity_confirmation_service = identity_confirmation_service
        app.state.operational_service = OperationalService(
            operational_repository,
            notification_repository=notification_repository,
            academic_email_sender=(academic_email_sender or _build_academic_email_sender()),
            academic_identity_resolver=identity_confirmation_service,
            report_task_executor=app.state.report_job_service,
            audit_service=app.state.audit_service,
            current_capability_repository=privilege_repository,
        )
        app.state.identity_confirmation_sender = confirmation_sender
        app.state.identity_confirmation_service.activate_legacy_cutover(
            correlation_id="application-activation"
        )
        app.state.local_identity_service = LocalIdentityService(
            repository=repository,
            notification_service=app.state.notification_service,
            audit_service=app.state.audit_service,
            identity_confirmation_service=app.state.identity_confirmation_service,
        )
        app.state.local_authentication_service = LocalAuthenticationService(
            repository=repository,
            identity_confirmation_service=app.state.identity_confirmation_service,
        )
        app.state.academic_profile_service = AcademicProfileService(
            repository=academic_repository
        )
        app.state.academic_catalog_service = AcademicCatalogService(
            repository=academic_catalog_repository,
            account_repository=repository,
            privilege_repository=privilege_repository,
            audit_service=app.state.audit_service,
        )
        app.state.academic_rule_version_service = AcademicRuleVersionService(
            repository=academic_catalog_repository,
            account_repository=repository,
            privilege_repository=privilege_repository,
            audit_service=app.state.audit_service,
        )
        app.state.academic_activity_catalog_service = AcademicActivityCatalogService(
            repository=academic_catalog_repository,
            binding_repository=academic_binding_repository,
            account_repository=repository,
            privilege_repository=privilege_repository,
            audit_service=app.state.audit_service,
        )
        app.state.curricular_context_service = CurricularContextService(
            repository=academic_repository,
            audit_service=app.state.audit_service,
            current_capability_repository=privilege_repository,
        )
        app.state.certificate_metadata_service = CertificateMetadataService(
            repository=academic_repository,
            evidence_storage=app.state.evidence_storage,
            max_upload_bytes=resolved_upload_max_bytes,
            certificate_ocr=build_certificate_ocr(**get_certificate_ocr_settings()),
            notification_service=app.state.notification_service,
            operational_service=app.state.operational_service,
            audit_service=app.state.audit_service,
            current_capability_repository=privilege_repository,
            current_account_repository=repository,
        )
        app.state.validator_course_scope_service = ValidatorCourseScopeService(
            repository=academic_repository,
            account_repository=repository,
            capability_repository=privilege_repository,
            audit_service=app.state.audit_service,
        )
        app.state.academic_binding_service = AcademicBindingService(
            repository=academic_binding_repository,
            validator_scope_service=app.state.validator_course_scope_service,
        )
        app.state.academic_submission_service = AcademicSubmissionService(
            repository=submission_repository,
            binding_repository=academic_binding_repository,
            catalog_repository=academic_catalog_repository,
            validator_scope_service=app.state.validator_course_scope_service,
            evidence_storage=app.state.evidence_storage,
            max_upload_bytes=resolved_upload_max_bytes,
            capability_repository=privilege_repository,
        )
        app.state.ov2_03_comparison_service = OV203ComparisonService(
            repository=academic_repository,
            evidence_storage=app.state.evidence_storage,
            audit_service=app.state.audit_service,
            audit_writer=audit_repository,
            database_dsn=resolved_database_dsn,
        )
        app.state.session_service = SignedSessionService(
            secret=session_secret or get_session_secret(),
            ttl_seconds=session_ttl_seconds
            if session_ttl_seconds is not None
            else 8 * 60 * 60,
        )
        app.state.session_cookie_secure = (
            session_cookie_secure
            if session_cookie_secure is not None
            else get_session_cookie_secure()
        )
        app.state.password_recovery_sender = recovery_sender
        app.state.password_recovery_service = PasswordRecoveryService(
            account_repository=repository,
            token_repository=repository,
            message_sender=recovery_sender,
            public_base_url=(
                password_recovery_public_base_url
                or get_password_recovery_public_base_url()
            ),
            token_ttl_seconds=(
                password_recovery_token_ttl_seconds
                if password_recovery_token_ttl_seconds is not None
                else get_password_recovery_token_ttl_seconds()
            ),
        )
        yield

    app = FastAPI(
        title="SGI Backend",
        summary="Backend minimo do V0 para credenciais locais, autenticacao e recuperacao.",
        lifespan=lifespan,
    )
    app.include_router(accounts_router)
    app.include_router(auth_router)
    app.include_router(academic_router)
    app.include_router(submissions_router)
    app.include_router(academic_reports_router)
    app.include_router(academic_dashboards_router)
    app.include_router(report_jobs_router)
    app.include_router(operational_router)

    @app.middleware("http")
    async def correlation_middleware(request, call_next):
        correlation_id = set_correlation_id(request.headers.get("X-SGI-Correlation-ID"))
        timer_context = {
            "method": request.method,
            "path": request.url.path,
        }
        complement_path = (
            request.method == "POST"
            and request.url.path.startswith("/academic/submissions/")
            and request.url.path.endswith("/complement")
        )
        if complement_path:
            content_length = request.headers.get("content-length")
            if content_length is not None:
                try:
                    if int(content_length) > MAX_COMPLEMENT_BODY_BYTES:
                        return JSONResponse(
                            status_code=413,
                            content={
                                "detail": {
                                    "code": "PAYLOAD_TOO_LARGE",
                                    "message": "O payload do complemento excede o limite de 2 MB para o comprovante.",
                                }
                            },
                        )
                except ValueError:
                    pass
            original_receive = request._receive
            received_bytes = 0

            async def limited_receive():
                nonlocal received_bytes
                message = await original_receive()
                if message.get("type") == "http.request":
                    received_bytes += len(message.get("body", b""))
                    if received_bytes > MAX_COMPLEMENT_BODY_BYTES:
                        raise _ComplementPayloadTooLarge
                return message

            request._receive = limited_receive
        try:
            response = await call_next(request)
        except _ComplementPayloadTooLarge:
            response = JSONResponse(
                status_code=413,
                content={
                    "detail": {
                        "code": "PAYLOAD_TOO_LARGE",
                        "message": "O payload do complemento excede o limite permitido.",
                    }
                },
            )
        except Exception as exc:
            structured_log(
                component="api",
                operation="http_request",
                result="ERROR",
                level="ERROR",
                correlation_id=correlation_id,
                error_type=type(exc).__name__,
                **timer_context,
            )
            clear_correlation_id()
            raise
        response.headers["X-SGI-Correlation-ID"] = correlation_id
        if request.url.path in {
            "/academic/reports/low-workload-students",
            "/academic/reports/hours-by-category",
        }:
            response.headers["Cache-Control"] = "no-store"
        structured_log(
            component="api",
            operation="http_request",
            result=str(response.status_code),
            correlation_id=correlation_id,
            **timer_context,
        )
        clear_correlation_id()
        return response
    return app


app = create_app()
