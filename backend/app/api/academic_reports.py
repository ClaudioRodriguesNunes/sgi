from __future__ import annotations

from datetime import UTC, date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.services.academic_reports import (
    AcademicReportsRepository,
    InvalidReportQueryError,
    ReportAuthorizationError,
    ReportResourceNotFoundError,
    normalize_id,
    normalize_page_size,
    normalize_semester,
    normalize_status,
    normalize_text,
)
from backend.app.services.duplicate_decisions import DuplicateDecisionError, DuplicateDecisionService
from backend.app.services.observability import get_correlation_id

router = APIRouter(prefix="/academic", tags=["academic-reports"])


class DuplicateDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str = Field(pattern="^(CONFIRMADA|AFASTADA)$")
    candidate_certificate_id: str = Field(min_length=1, max_length=80)
    candidate_revision_id: str = Field(min_length=1, max_length=120)
    justification: str = Field(min_length=1, max_length=2000)
    evidence_snapshot_id: str = Field(min_length=1, max_length=120)
    evidence_snapshot_digest_sha256: str = Field(pattern="^[0-9a-f]{64}$")


class ReportPageDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_size: int = Field(ge=1, le=100)
    has_more: bool
    next_cursor: str | None


class ReportQueryDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_type: str
    filters: dict[str, str | int | None]
    order: list[str]
    reference_at: str


class ReportMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    unit: str
    value: int = Field(ge=0)


class ReportLimitation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    message: str


class ReportStudent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str
    name: str
    enrollment: str


class ReportCourse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str
    code: str
    name: str


class OperationalReportCourseOption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str
    code: str
    name: str
    active: bool


class OperationalReportGradeOption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grade_id: str
    name: str


class OperationalReportCourseGradeOption(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str
    code: str
    name: str
    grades: list[OperationalReportGradeOption]


class CourseGradeComparisonSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: str = Field(min_length=1, max_length=80)
    grade_id: str = Field(min_length=1, max_length=80)


class CourseGradeComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selections: list[CourseGradeComparisonSelection] = Field(min_length=2, max_length=8)
    reference_semester: str | None = Field(default=None, max_length=80)
    rule_version_id: str | None = Field(default=None, max_length=80)
    category_id: str | None = Field(default=None, max_length=80)
    subcategory_id: str | None = Field(default=None, max_length=80)


class ReportGrade(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grade_id: str
    name: str


class ReportRuleSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: str
    version_number: int = Field(ge=1)
    checksum: str = Field(pattern="^[0-9a-f]{64}$")


class ContributingRuleSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: str | None
    checksum: str | None


class ReportHoursTotals(BaseModel):
    model_config = ConfigDict(extra="forbid")
    declared_hours: int = Field(ge=0)
    calculated_hours: int | None = Field(default=None, ge=0)
    approved_hours: int = Field(ge=0)


class LowWorkloadCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    basis: Literal["APPROVED_HOURS"]
    minimum_required_hours: int | None = Field(default=None, ge=0)
    observed_approved_hours: int = Field(ge=0)
    missing_hours: int | None = Field(default=None, ge=0)


class LowWorkloadStudentItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    student: ReportStudent
    course: ReportCourse
    grade: ReportGrade
    target_rule: ReportRuleSnapshot | None
    contributing_rule_versions: list[ContributingRuleSnapshot]
    criterion: LowWorkloadCriterion
    totals: ReportHoursTotals
    classification: Literal["BELOW_EXPECTED", "INCONCLUSIVE"]
    limitations: list[ReportLimitation]


class LowWorkloadStudentsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[LowWorkloadStudentItem]
    page: ReportPageDefinition
    query_definition: ReportQueryDefinition
    metric: ReportMetric


class HoursGroupKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course_id: str
    grade_id: str | None
    rule_version_id: str | None
    category_id: str | None
    subcategory_id: str | None


class ReportCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category_id: str
    name: str | None
    label_source: Literal["SNAPSHOT", "CURRENT_CATALOG", "UNAVAILABLE"]


class ReportSubcategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subcategory_id: str
    name: str | None
    label_source: Literal["SNAPSHOT", "CURRENT_CATALOG", "UNAVAILABLE"]


class HoursByCategoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_key: HoursGroupKey
    course: ReportCourse
    grade: ReportGrade | None
    rule_snapshot: ReportRuleSnapshot | None
    category: ReportCategory | None
    subcategory: ReportSubcategory | None
    classification_status: Literal["UNCHANGED", "CHANGED_BY_DOCENTE", "LEGACY_INCONCLUSIVE"]
    calculation_status: Literal["COMPLETE", "INCONCLUSIVE"]
    totals: ReportHoursTotals
    contributions_count: int = Field(ge=1)
    limitations: list[ReportLimitation]


class HoursByCategoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[HoursByCategoryItem]
    page: ReportPageDefinition
    query_definition: ReportQueryDefinition
    metric: ReportMetric


class ComparisonMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Literal["DECLARED_HOURS", "CALCULATED_HOURS", "APPROVED_HOURS", "REQUIRED_HOURS", "MISSING_HOURS"]
    unit: Literal["HOURS"]
    value: int | None = Field(default=None, ge=0)
    state: Literal["COMPLETE", "INCONCLUSIVE"]
    calculation_status: Literal["COMPLETE", "INCONCLUSIVE"]
    availability: Literal["PRESENT", "ABSENT", "INCONCLUSIVE"]
    formula: str
    population: str
    limitations: list[ReportLimitation]


class ComparisonRuleContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versions: list[ReportRuleSnapshot]
    version_ids: list[str]
    checksums: list[str]
    reference_at: str


class ComparisonSideResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    course: ReportCourse
    grade: ReportGrade
    rule_context: ComparisonRuleContext
    metrics: list[ComparisonMetric]
    breakdowns: list[HoursByCategoryItem]
    limitations: list[ReportLimitation]
    query_definition: ReportQueryDefinition
    generated_at: str
    correlation_id: str


class CourseComparisonResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sides: list[ComparisonSideResponse]
    filters: dict[str, str | None]
    query_definition: ReportQueryDefinition
    correlation_id: str


def get_reports_repository(request: Request) -> AcademicReportsRepository:
    return AcademicReportsRepository(request.app.state.database_dsn)


def get_duplicate_decision_service(request: Request) -> DuplicateDecisionService:
    return DuplicateDecisionService(request.app.state.database_dsn)


def _error(exc: Exception) -> HTTPException:
    message = str(exc)
    if isinstance(exc, ReportAuthorizationError):
        status = 403
        code = "CAPABILITY_REQUIRED"
    elif isinstance(exc, ReportResourceNotFoundError):
        status = 404
        code = "RESOURCE_NOT_FOUND"
    elif isinstance(exc, InvalidReportQueryError):
        status = 422 if exc.code == "INVALID_QUERY" else 400
        code = exc.code
        return HTTPException(status_code=status, detail={"code": code, "message": str(exc), "correlation_id": get_correlation_id(), "field_errors": exc.field_errors}, headers={"Cache-Control": "no-store"})
    else:
        status = 500
        code = "REPORT_QUERY_FAILED"
        message = "Não foi possível concluir a consulta."
    return HTTPException(status_code=status, detail={"code": code, "message": message, "correlation_id": get_correlation_id(), "field_errors": []}, headers={"Cache-Control": "no-store"})


def _headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get(
    "/reports/authorized-courses",
    response_model=list[OperationalReportCourseOption],
)
def operational_report_courses(
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> list[dict[str, Any]]:
    _headers(response)
    try:
        return repository.operational_report_courses(current_account)
    except Exception as exc:
        raise _error(exc) from exc


@router.get(
    "/reports/authorized-course-grades",
    response_model=list[OperationalReportCourseGradeOption],
)
def operational_report_course_grades(
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> list[dict[str, Any]]:
    _headers(response)
    try:
        return repository.operational_report_course_grades(current_account)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/reports/course-comparison", response_model=CourseComparisonResponse)
def compare_courses(
    payload: CourseGradeComparisonRequest,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        return repository.compare_courses(
            current_account,
            selections=[selection.model_dump() for selection in payload.selections],
            filters={
                "reference_semester": payload.reference_semester,
                "rule_version_id": payload.rule_version_id,
                "category_id": payload.category_id,
                "subcategory_id": payload.subcategory_id,
            },
        )
    except Exception as exc:
        raise _error(exc) from exc


def _page(page) -> dict[str, Any]:
    def public_item(item: Any) -> Any:
        if isinstance(item, dict):
            return {key: public_item(value) for key, value in item.items() if not key.startswith("_")}
        if isinstance(item, list):
            return [public_item(value) for value in item]
        return item

    return {
        "items": public_item(page.items),
        "page": {"page_size": page.page_size, "has_more": page.has_more, "next_cursor": page.next_cursor},
        "query_definition": {"report_type": page.report_type, "filters": page.filters, "order": page.order, "reference_at": page.reference_at.astimezone(UTC).isoformat().replace("+00:00", "Z")},
        "metric": {"name": page.metric_name, "unit": page.metric_unit, "value": page.metric_value},
    }


def _common_page(page_size: int | None, cursor: str | None) -> tuple[int, str | None]:
    return normalize_page_size(page_size), cursor


def _required_id(value: str | None, field: str) -> str:
    normalized = normalize_id(value, field)
    if normalized is None:
        raise InvalidReportQueryError(
            f"{field} é obrigatório.",
            field_errors=[{"field": field, "code": "REQUIRED"}],
        )
    return normalized


@router.get("/certificates/history")
def read_certificate_history(
    response: Response,
    q: str | None = Query(default=None),
    reference_semester: str | None = Query(default=None),
    category_id: str | None = Query(default=None),
    docente_status: str | None = Query(default=None),
    institutional_status: str | None = Query(default=None),
    page_size: int | None = Query(default=None),
    cursor: str | None = Query(default=None),
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        size, cursor = _common_page(page_size, cursor)
        filters = {"q": normalize_text(q), "reference_semester": normalize_semester(reference_semester), "category_id": normalize_id(category_id, "category_id"), "docente_status": normalize_status(docente_status, "docente_status"), "institutional_status": normalize_status(institutional_status, "institutional_status"), "page_size": size}
        course_ids = repository.authorize_history(current_account)
        return _page(repository.list_history(current_account, filters, course_ids, size, cursor))
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/validator-certificates/{certificate_id}/student-context")
def read_validator_student_context(
    certificate_id: str,
    response: Response,
    docente_status: str | None = Query(default=None),
    institutional_status: str | None = Query(default=None),
    page_size: int | None = Query(default=None),
    cursor: str | None = Query(default=None),
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        size, cursor = _common_page(page_size, cursor)
        filters = {"docente_status": normalize_status(docente_status, "docente_status"), "institutional_status": normalize_status(institutional_status, "institutional_status"), "page_size": size}
        course_ids = repository.authorize(current_account, Capability.VALIDATE_CERTIFICATES)
        current, history = repository.list_context(current_account, certificate_id, filters, course_ids, size, cursor)
        return {"current": current, "student": current["student"], "course": current["course"], "history": _page(history)}
    except Exception as exc:
        raise _error(exc) from exc


def _read_report(
    *, report_type: str, response: Response, current_account: UserAccount, repository: AcademicReportsRepository,
    q: str | None, reference_semester: str | None, category_id: str | None, grade_id: str | None, course_id: str | None,
    docente_status: str | None, institutional_status: str | None, decided_from: date | None, decided_to: date | None,
    page_size: int | None, cursor: str | None, rejected: bool = False,
) -> dict[str, Any]:
    size, cursor = _common_page(page_size, cursor)
    normalized_q = normalize_text(q)
    normalized_semester = normalize_semester(reference_semester)
    normalized_category = normalize_id(category_id, "category_id")
    normalized_grade = normalize_id(grade_id, "grade_id")
    normalized_course = normalize_id(course_id, "course_id")
    if report_type == "REJECTED_CERTIFICATES":
        filters = {"q": normalized_q, "decided_from": decided_from.isoformat() if decided_from else None, "decided_to": decided_to.isoformat() if decided_to else None, "course_id": normalized_course, "page_size": size}
    else:
        filters = {"q": normalized_q, "reference_semester": normalized_semester, "category_id": normalized_category, "grade_id": normalized_grade, "course_id": normalized_course, "page_size": size}
    if report_type == "REJECTED_CERTIFICATES":
        if decided_from and decided_to and decided_from > decided_to:
            raise InvalidReportQueryError("decided_from não pode ser posterior a decided_to.", code="INVALID_DATE_RANGE")
    course_ids = repository.authorize(current_account, Capability.VIEW_OPERATIONAL_REPORTS, course_id=normalized_course)
    page = repository.list_report(current_account, report_type, filters, course_ids, size, cursor, ["decided_at:desc", "certificate_id:desc"] if rejected else (["submitted_at:asc", "certificate_id:asc"] if report_type in {"PENDING_VALIDATION", "AWAITING_IDUFF"} else ["submitted_at:desc", "certificate_id:desc"]), rejected=rejected)
    return _page(page)


@router.get("/reports/pending-validation")
def pending_validation(
    response: Response, q: str | None = None, reference_semester: str | None = None, category_id: str | None = None, grade_id: str | None = None, course_id: str | None = None, page_size: int | None = None, cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account), repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        return _read_report(report_type="PENDING_VALIDATION", response=response, current_account=current_account, repository=repository, q=q, reference_semester=reference_semester, category_id=category_id, grade_id=grade_id, course_id=course_id, docente_status="SUBMETIDO", institutional_status=None, decided_from=None, decided_to=None, page_size=page_size, cursor=cursor)
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/reports/awaiting-iduff")
def awaiting_iduff(
    response: Response, q: str | None = None, reference_semester: str | None = None, category_id: str | None = None, grade_id: str | None = None, course_id: str | None = None, page_size: int | None = None, cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account), repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        return _read_report(report_type="AWAITING_IDUFF", response=response, current_account=current_account, repository=repository, q=q, reference_semester=reference_semester, category_id=category_id, grade_id=grade_id, course_id=course_id, docente_status=None, institutional_status="AGUARDANDO_CONFIRMACAO_IDUFF", decided_from=None, decided_to=None, page_size=page_size, cursor=cursor)
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/reports/rejected-certificates")
def rejected_certificates(
    response: Response, q: str | None = None, decided_from: date | None = None, decided_to: date | None = None, course_id: str | None = None, page_size: int | None = None, cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account), repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        return _read_report(report_type="REJECTED_CERTIFICATES", response=response, current_account=current_account, repository=repository, q=q, reference_semester=None, category_id=None, grade_id=None, course_id=course_id, docente_status=None, institutional_status=None, decided_from=decided_from, decided_to=decided_to, page_size=page_size, cursor=cursor, rejected=True)
    except Exception as exc:
        raise _error(exc) from exc


@router.get(
    "/reports/low-workload-students",
    response_model=LowWorkloadStudentsResponse,
)
def low_workload_students(
    response: Response,
    course_id: str | None = None,
    grade_id: str | None = None,
    rule_version_id: str | None = None,
    q: str | None = None,
    page_size: int | None = None,
    cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        size, cursor = _common_page(page_size, cursor)
        course = _required_id(course_id, "course_id")
        filters = {
            "course_id": course,
            "grade_id": normalize_id(grade_id, "grade_id"),
            "rule_version_id": normalize_id(rule_version_id, "rule_version_id"),
            "q": normalize_text(q),
            "page_size": size,
        }
        course_ids = repository.authorize_operational_aggregate(
            current_account, course_id=course
        )
        return _page(
            repository.low_workload_students(
                current_account,
                filters=filters,
                course_ids=course_ids,
                page_size=size,
                cursor=cursor,
            )
        )
    except Exception as exc:
        raise _error(exc) from exc


@router.get(
    "/reports/hours-by-category",
    response_model=HoursByCategoryResponse,
)
def hours_by_category(
    response: Response,
    course_id: str | None = None,
    grade_id: str | None = None,
    rule_version_id: str | None = None,
    category_id: str | None = None,
    subcategory_id: str | None = None,
    page_size: int | None = None,
    cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        size, cursor = _common_page(page_size, cursor)
        course = _required_id(course_id, "course_id")
        filters = {
            "course_id": course,
            "grade_id": normalize_id(grade_id, "grade_id"),
            "rule_version_id": normalize_id(rule_version_id, "rule_version_id"),
            "category_id": normalize_id(category_id, "category_id"),
            "subcategory_id": normalize_id(subcategory_id, "subcategory_id"),
            "page_size": size,
        }
        course_ids = repository.authorize_operational_aggregate(
            current_account, course_id=course
        )
        return _page(
            repository.hours_by_category(
                current_account,
                filters=filters,
                course_ids=course_ids,
                page_size=size,
                cursor=cursor,
            )
        )
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/reports/students")
def report_students(
    response: Response, q: str | None = None, course_id: str | None = None, page_size: int | None = None, cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account), repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        size, cursor = _common_page(page_size, cursor)
        q = normalize_text(q)
        course_id = normalize_id(course_id, "course_id")
        course_ids = repository.authorize(current_account, Capability.VIEW_OPERATIONAL_REPORTS, course_id=course_id)
        return _page(repository.directory(current_account, q=q, course_id=course_id, course_ids=course_ids, page_size=size, cursor=cursor))
    except Exception as exc:
        raise _error(exc) from exc


def _hours_response(
    response: Response, current_account: UserAccount, repository: AcademicReportsRepository, student_id: str, course_id: str, reference_semester: str | None, category_id: str | None, page_size: int | None, cursor: str | None,
) -> dict[str, Any]:
    size, cursor = _common_page(page_size, cursor)
    course_id = normalize_id(course_id, "course_id")
    if course_id is None:
        raise InvalidReportQueryError("course_id é obrigatório.", field_errors=[{"field": "course_id", "code": "REQUIRED"}])
    filters = {"reference_semester": normalize_semester(reference_semester), "category_id": normalize_id(category_id, "category_id"), "course_id": course_id, "page_size": size}
    course_ids = repository.authorize(current_account, Capability.VIEW_OPERATIONAL_REPORTS, course_id=course_id, ownership_user_id=student_id if current_account.profile is UserProfile.ALUNO else None)
    return repository.hours(current_account, student_id=student_id, course_id=course_id, filters=filters, course_ids=course_ids, page_size=size, cursor=cursor)


@router.get("/reports/me/hours")
def own_hours(
    response: Response, reference_semester: str | None = None, category_id: str | None = None, page_size: int | None = None, cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account), repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        size, cursor = _common_page(page_size, cursor)
        filters = {"reference_semester": normalize_semester(reference_semester), "category_id": normalize_id(category_id, "category_id"), "page_size": size}
        course_ids = repository.authorize(current_account, Capability.VIEW_OPERATIONAL_REPORTS, ownership_user_id=current_account.user_id)
        course_id = course_ids[0] if len(course_ids) == 1 else (course_ids[0] if course_ids else "")
        if not course_id:
            raise ReportResourceNotFoundError("Curso do aluno não encontrado.")
        return repository.hours(current_account, student_id=current_account.user_id, course_id=course_id, filters=filters, course_ids=(course_id,), page_size=size, cursor=cursor, report_type="STUDENT_HOURS_SELF")
    except Exception as exc:
        raise _error(exc) from exc


@router.get("/reports/students/{student_id}/hours")
def scoped_hours(
    student_id: str, response: Response, course_id: str | None = None, reference_semester: str | None = None, category_id: str | None = None, page_size: int | None = None, cursor: str | None = None,
    current_account: UserAccount = Depends(get_current_account), repository: AcademicReportsRepository = Depends(get_reports_repository),
) -> dict[str, Any]:
    _headers(response)
    try:
        student_id = normalize_id(student_id, "student_id") or ""
        return _hours_response(response, current_account, repository, student_id, course_id or "", reference_semester, category_id, page_size, cursor)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/validator-certificates/{certificate_id}/duplicate-decision", status_code=201)
def create_duplicate_decision(
    certificate_id: str,
    payload: DuplicateDecisionRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_account: UserAccount = Depends(get_current_account),
    repository: AcademicReportsRepository = Depends(get_reports_repository),
    service: DuplicateDecisionService = Depends(get_duplicate_decision_service),
) -> dict[str, Any]:
    _headers(response)
    try:
        course_ids = repository.authorize(current_account, Capability.VALIDATE_CERTIFICATES)
        result = service.decide(current_account, certificate_id=certificate_id, outcome=payload.outcome, candidate_certificate_id=payload.candidate_certificate_id, candidate_revision_id=payload.candidate_revision_id, justification=payload.justification, evidence_snapshot_id=payload.evidence_snapshot_id, evidence_snapshot_digest_sha256=payload.evidence_snapshot_digest_sha256, if_match=if_match, idempotency_key=idempotency_key, course_ids=course_ids, correlation_id=get_correlation_id())
        response.status_code = 200 if result.replay else 201
        if result.replay:
            response.headers["Idempotent-Replay"] = "true"
        return result.payload
    except DuplicateDecisionError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc), "correlation_id": get_correlation_id(), "field_errors": []}) from exc
    except Exception as exc:
        raise _error(exc) from exc
