from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response

from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import UserAccount
from backend.app.services.academic_dashboards import AcademicDashboardService, DashboardError
from backend.app.services.observability import get_correlation_id
from backend.app.services.report_jobs import ReportJobError, ReportJobService


router = APIRouter(prefix="/academic", tags=["academic-dashboards"])


def get_dashboard_service(request: Request) -> AcademicDashboardService:
    return request.app.state.academic_dashboard_service


def get_report_job_service(request: Request) -> ReportJobService:
    return request.app.state.report_job_service


def _failure(exc: DashboardError | ReportJobError) -> HTTPException:
    return HTTPException(
        status_code=exc.status,
        detail={
            "code": exc.code,
            "message": str(exc),
            "correlation_id": get_correlation_id(),
            "field_errors": getattr(exc, "field_errors", []),
        },
        headers={"Cache-Control": "no-store"},
    )


def _read_dashboard(
    dashboard_type: Literal["VALIDATOR", "ADMIN"],
    *,
    response: Response,
    actor: UserAccount,
    service: AcademicDashboardService,
    jobs: ReportJobService,
    idempotency_key: str | None,
    course_id: str | None,
    reference_semester: str | None,
    grade_id: str | None,
    rule_version_id: str | None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    filters = {
        "course_id": course_id,
        "reference_semester": reference_semester,
        "grade_id": grade_id,
        "rule_version_id": rule_version_id,
    }
    try:
        normalized, scope = service.resolve_scope(actor, dashboard_type=dashboard_type, filters=filters)
        if service.requires_async(dashboard_type, scope):
            if idempotency_key is None:
                raise DashboardError(
                    "Idempotency-Key é obrigatório para consulta multicurso.",
                    code="PRECONDITION_REQUIRED",
                    status=428,
                )
            report_type = "VALIDATOR_DASHBOARD" if dashboard_type == "VALIDATOR" else "ADMIN_DASHBOARD"
            created = jobs.create(
                actor,
                report_type=report_type,
                filters=normalized,
                idempotency_key=idempotency_key,
                export=False,
            )
            response.status_code = 200 if created.replay else 202
            if created.replay:
                response.headers["Idempotent-Replay"] = "true"
            return jobs.dashboard_request_payload(created.task, actor)
        return service.build(actor, dashboard_type=dashboard_type, filters=normalized, course_ids=scope)
    except (DashboardError, ReportJobError) as exc:
        raise _failure(exc) from exc


@router.get("/validator-dashboard")
def validator_dashboard(
    response: Response,
    course_id: str | None = Query(default=None, max_length=80),
    reference_semester: str | None = Query(default=None, max_length=6),
    grade_id: str | None = Query(default=None, max_length=80),
    rule_version_id: str | None = Query(default=None, max_length=80),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: UserAccount = Depends(get_current_account),
    service: AcademicDashboardService = Depends(get_dashboard_service),
    jobs: ReportJobService = Depends(get_report_job_service),
) -> dict[str, Any]:
    return _read_dashboard(
        "VALIDATOR", response=response, actor=actor, service=service, jobs=jobs,
        idempotency_key=idempotency_key, course_id=course_id,
        reference_semester=reference_semester, grade_id=grade_id,
        rule_version_id=rule_version_id,
    )


@router.get("/admin-dashboard")
def admin_dashboard(
    response: Response,
    course_id: str | None = Query(default=None, max_length=80),
    reference_semester: str | None = Query(default=None, max_length=6),
    grade_id: str | None = Query(default=None, max_length=80),
    rule_version_id: str | None = Query(default=None, max_length=80),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: UserAccount = Depends(get_current_account),
    service: AcademicDashboardService = Depends(get_dashboard_service),
    jobs: ReportJobService = Depends(get_report_job_service),
) -> dict[str, Any]:
    return _read_dashboard(
        "ADMIN", response=response, actor=actor, service=service, jobs=jobs,
        idempotency_key=idempotency_key, course_id=course_id,
        reference_semester=reference_semester, grade_id=grade_id,
        rule_version_id=rule_version_id,
    )
