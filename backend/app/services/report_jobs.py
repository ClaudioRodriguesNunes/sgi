from __future__ import annotations

import csv
import hashlib
import io
import json
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Iterator
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability, is_capability_compatible
from backend.app.domain.operations import Task, TaskStatus, TaskType
from backend.app.services.academic_reports import (
    ADVANCED_REPORT_TYPES,
    ANALYTICAL_MEASURES,
    SCHOLARSHIP_CONDITIONS,
    AcademicReportsRepository,
    InvalidReportQueryError,
    ReportAuthorizationError,
    ReportResourceNotFoundError,
    decode_cursor,
    encode_cursor,
    normalize_id,
    normalize_semester,
    normalize_text,
)
from backend.app.services.artifact_storage import ArtifactIntegrityError, ArtifactStorage
from backend.app.services.academic_dashboards import (
    ASYNC_DASHBOARD_TYPES,
    AcademicDashboardService,
)
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.observability import get_correlation_id, structured_log


REPORT_DEFINITIONS: dict[str, dict[str, Any]] = {
    "DIST_REFERENCE_SEMESTER": {
        "filters": (
            "course_id", "grade_id", "category_id", "subcategory_id",
            "realization_month", "realization_year", "project_condition",
            "project_name", "scholarship_condition",
        ),
        "order": ["reference_semester:asc"],
        "headers": "reference_semester,declared_hours,calculated_hours,approved_hours,contributions_count,calculation_status,limitations_json".split(","),
    },
    "PROJECT_HOURS": {
        "filters": (
            "reference_semester", "course_id", "grade_id", "category_id",
            "subcategory_id", "realization_month", "realization_year",
            "scholarship_condition",
        ),
        "order": ["approved_hours:desc:nulls_last", "project_name:asc"],
        "headers": "project_name,declared_hours,calculated_hours,approved_hours,contributions_count,calculation_status,limitations_json".split(","),
    },
    "SCHOLARSHIP_HOURS": {
        "filters": (
            "reference_semester", "course_id", "grade_id", "category_id",
            "subcategory_id", "realization_month", "realization_year",
            "project_condition",
        ),
        "order": ["COM_BOLSA:asc", "SEM_BOLSA:asc", "DESCONHECIDO:asc"],
        "headers": "scholarship_condition,declared_hours,calculated_hours,approved_hours,contributions_count,calculation_status,limitations_json".split(","),
    },
    "PENDING_VALIDATION": {
        "filters": ("q", "reference_semester", "category_id", "grade_id", "course_id"),
        "order": ["submitted_at:asc", "certificate_id:asc"],
        "headers": "certificate_id,current_revision_id,revision_number,student_user_id,student_name,student_enrollment,course_id,course_code,course_name,grade_id,grade_name,category_id,category_nature,category_subtype,activity_title,declared_hours,reference_semester,docente_status,institutional_status,submitted_at,decided_at".split(","),
    },
    "AWAITING_IDUFF": {
        "filters": ("q", "reference_semester", "category_id", "grade_id", "course_id"),
        "order": ["submitted_at:asc", "certificate_id:asc"],
        "headers": "certificate_id,current_revision_id,revision_number,student_user_id,student_name,student_enrollment,course_id,course_code,course_name,grade_id,grade_name,category_id,category_nature,category_subtype,activity_title,declared_hours,reference_semester,docente_status,institutional_status,submitted_at,decided_at".split(","),
    },
    "REJECTED_CERTIFICATES": {
        "filters": ("q", "decided_from", "decided_to", "course_id"),
        "order": ["decided_at:desc", "certificate_id:desc"],
        "headers": "certificate_id,current_revision_id,revision_number,student_user_id,student_name,student_enrollment,course_id,course_code,course_name,grade_id,grade_name,category_id,category_nature,category_subtype,activity_title,declared_hours,reference_semester,docente_status,institutional_status,submitted_at,decided_at,rejection_justification,rejection_author_user_id,rejection_author_name,rejection_decided_at,rejection_metadata_status".split(","),
    },
    "STUDENT_HOURS_SCOPED": {
        "filters": ("student_id", "course_id", "reference_semester", "category_id"),
        "required": ("student_id", "course_id"),
        "order": ["submitted_at:desc", "certificate_id:desc"],
        "headers": "student_user_id,student_name,student_enrollment,course_id,course_code,course_name,summary_calculation_status,summary_declared_hours,summary_calculated_hours,summary_approved_hours,summary_awaiting_iduff_hours,summary_confirmed_hours,summary_limitations_json,certificate_id,revision_id,category_id,category_nature,category_subtype,declared_hours,calculated_hours,approved_hours,docente_status,institutional_status,rule_version_id,rule_checksum,submitted_at".split(","),
    },
    "LOW_WORKLOAD_STUDENTS": {
        "filters": ("course_id", "grade_id", "rule_version_id", "q"),
        "required": ("course_id",),
        "order": ["missing_hours:desc nulls last", "name:asc", "enrollment:asc", "student_id:asc"],
        "headers": "student_user_id,student_name,student_enrollment,course_id,course_code,course_name,grade_id,grade_name,target_rule_version_id,target_rule_version_number,target_rule_checksum,contributing_rule_versions_json,criterion_basis,minimum_required_hours,observed_approved_hours,missing_hours,declared_hours,calculated_hours,approved_hours,classification,limitations_json".split(","),
    },
    "HOURS_BY_CATEGORY": {
        "filters": ("course_id", "grade_id", "rule_version_id", "category_id", "subcategory_id"),
        "required": ("course_id",),
        "order": ["course_id:asc", "grade_id:asc nulls last", "rule_version_id:asc nulls last", "category_id:asc nulls last", "subcategory_id:asc nulls last"],
        "headers": "group_course_id,group_grade_id,group_rule_version_id,group_category_id,group_subcategory_id,course_code,course_name,grade_name,rule_version_number,rule_checksum,category_name,category_label_source,subcategory_name,subcategory_label_source,classification_status,calculation_status,declared_hours,calculated_hours,approved_hours,contributions_count,limitations_json".split(","),
    },
    "VALIDATOR_DASHBOARD": {
        "filters": ("course_id", "reference_semester", "grade_id", "rule_version_id"),
        "order": ["dashboard-envelope:asc"],
        "headers": [],
    },
    "ADMIN_DASHBOARD": {
        "filters": ("course_id", "reference_semester", "grade_id", "rule_version_id"),
        "order": ["dashboard-envelope:asc"],
        "headers": [],
    },
}

NUMERIC_CSV_FIELDS = {
    "revision_number", "declared_hours", "summary_declared_hours",
    "summary_calculated_hours", "summary_approved_hours", "summary_awaiting_iduff_hours",
    "summary_confirmed_hours", "calculated_hours", "approved_hours",
    "target_rule_version_number", "minimum_required_hours", "observed_approved_hours",
    "missing_hours", "rule_version_number", "contributions_count",
}


class ReportJobError(Exception):
    def __init__(self, message: str, *, code: str, status: int, recoverable: bool = False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.recoverable = recoverable


@dataclass(frozen=True, slots=True)
class CreatedReportTask:
    task: Task
    replay: bool


def dashboard_public_state(task: Task) -> str:
    """Map the OV2-06 persisted task model to the approved OV2-07 public model."""
    if task.failure_code == "TASK_EXPIRED" and task.status is TaskStatus.FAILED_FINAL:
        return "EXPIRED"
    if task.status is TaskStatus.RUNNING and task.cancel_requested_at is not None:
        return "CANCEL_REQUESTED"
    if task.status in {TaskStatus.PENDING, TaskStatus.RETRY_SCHEDULED}:
        return "QUEUED"
    if task.status is TaskStatus.FAILED_FINAL:
        return "FAILED"
    return task.status.value


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default).encode("utf-8")


def _json_default(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat().replace("+00:00", "Z")
    raise TypeError(type(value).__name__)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _export_filename(report_type: str, reference_at: datetime) -> str:
    """Build the persisted CSV name accepted by V17's temporal contract."""
    return f"{report_type.lower().replace('_', '-')}-{reference_at.strftime('%Y%m%dT%H%M%SZ')}.csv"


def _public(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _public(item) for key, item in value.items() if not key.startswith("_")}
    if isinstance(value, list):
        return [_public(item) for item in value]
    return value


def neutralize_csv_formula(value: str) -> str:
    index = 0
    while index < len(value) and (value[index] == " " or ord(value[index]) <= 31 or ord(value[index]) == 127):
        index += 1
    if index < len(value) and value[index] in "=+-@":
        return "'" + value
    return value


def _csv_line(values: list[Any], headers: list[str]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=",", quotechar='"', lineterminator="\r\n")
    encoded: list[Any] = []
    for header, value in zip(headers, values, strict=True):
        if value is None:
            encoded.append("")
        elif isinstance(value, datetime):
            encoded.append(value.astimezone(UTC).isoformat().replace("+00:00", "Z"))
        elif isinstance(value, date):
            encoded.append(value.isoformat())
        elif header.endswith("_json"):
            encoded.append(neutralize_csv_formula(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))))
        elif header in NUMERIC_CSV_FIELDS and isinstance(value, int) and not isinstance(value, bool):
            encoded.append(value)
        else:
            encoded.append(neutralize_csv_formula(str(value)))
    writer.writerow(encoded)
    return stream.getvalue().encode("utf-8")


class ReportJobService:
    def __init__(
        self,
        dsn: str,
        reports: AcademicReportsRepository,
        accounts: Any,
        storage: ArtifactStorage,
        audit_service: AuditService | None = None,
        dashboard_service: AcademicDashboardService | None = None,
    ) -> None:
        self._dsn = dsn
        self._reports = reports
        self._accounts = accounts
        self._storage = storage
        self._audit_service = audit_service
        self._dashboard_service = dashboard_service

    def capabilities(self, actor: UserAccount) -> dict[str, bool]:
        grants = self._reports.capabilities(actor.user_id)
        return {
            "can_view": Capability.VIEW_OPERATIONAL_REPORTS in grants,
            "can_export": self._export_actor_eligible(actor) and {
                Capability.VIEW_OPERATIONAL_REPORTS,
                Capability.EXPORT_DATA,
            }.issubset(grants),
            "can_reprocess": Capability.REPROCESS_TASKS in grants,
            "can_view_dashboards": Capability.VIEW_DASHBOARDS in grants,
        }

    def create(
        self,
        actor: UserAccount,
        *,
        report_type: str,
        filters: dict[str, Any],
        idempotency_key: str,
        export: bool,
        measures: list[str] | None = None,
    ) -> CreatedReportTask:
        if not 8 <= len(idempotency_key) <= 200:
            raise ReportJobError("Idempotency-Key deve ter entre 8 e 200 caracteres.", code="INVALID_QUERY", status=422)
        try:
            normalized = self._normalize(report_type, filters)
            if report_type in ADVANCED_REPORT_TYPES:
                normalized["_measures"] = self._normalize_measures(report_type, measures)
            elif measures is not None:
                raise ReportJobError(
                    "Medidas não são aplicáveis a este relatório.",
                    code="INVALID_QUERY",
                    status=422,
                )
        except InvalidReportQueryError as exc:
            raise ReportJobError(str(exc), code="INVALID_QUERY", status=422) from exc
        dashboard = report_type in ASYNC_DASHBOARD_TYPES
        if export and dashboard:
            raise ReportJobError(
                "Dashboards não podem ser exportados.",
                code="DASHBOARD_EXPORT_NOT_ALLOWED",
                status=422,
            )
        if export and not self._export_actor_eligible(actor):
            raise ReportJobError(
                "Exportação indisponível para este perfil.",
                code="CAPABILITY_REQUIRED",
                status=403,
            )
        required = (
            Capability.VIEW_DASHBOARDS
            if dashboard
            else (Capability.EXPORT_DATA if export else Capability.VIEW_OPERATIONAL_REPORTS)
        )
        if export and Capability.VIEW_OPERATIONAL_REPORTS not in self._reports.capabilities(actor.user_id):
            raise ReportJobError("Capacidade de visualização obrigatória.", code="CAPABILITY_REQUIRED", status=403)
        try:
            course_ids = self._reports.authorize(actor, required, course_id=normalized.get("course_id"), ownership_user_id=normalized.get("student_id") if actor.profile is UserProfile.ALUNO else None)
        except (ReportAuthorizationError, ReportResourceNotFoundError) as exc:
            raise ReportJobError("Conta sem autoridade funcional e de curso.", code="CAPABILITY_REQUIRED", status=403) from exc
        if not course_ids:
            raise ReportJobError("Nenhum curso autorizado.", code="CAPABILITY_REQUIRED", status=403)
        definition = REPORT_DEFINITIONS[report_type]
        scope = tuple(sorted(course_ids))
        operation = "export" if export else "snapshot"
        fingerprint = _digest({"operation": operation, "actor": actor.user_id, "report_type": report_type, "filters": normalized, "scope": scope})
        now = datetime.now(UTC)
        task_id, resource_id = str(uuid4()), str(uuid4())
        task_type = TaskType.GENERATE_REPORT_CSV if export else TaskType.GENERATE_REPORT_SNAPSHOT
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"report-job:{operation}:{actor.user_id}:{idempotency_key}",),
            )
            table = "sgi_report_exports" if export else "sgi_report_executions"
            existing = connection.execute(
                f"SELECT task_id, request_fingerprint FROM {table} WHERE requested_by_user_id=%s AND client_idempotency_key=%s",
                (actor.user_id, idempotency_key),
            ).fetchone()
            if existing:
                if existing["request_fingerprint"] != fingerprint:
                    raise ReportJobError("Chave idempotente já usada com outra solicitação.", code="IDEMPOTENCY_CONFLICT", status=409)
                task = self._task(connection, str(existing["task_id"]))
                if task is None:
                    raise ReportJobError("Tarefa inconsistente.", code="RESULT_INTEGRITY_FAILURE", status=500)
                self._audit_user(
                    actor,
                    action_type="REPORT_EXPORT_REQUEST_REPLAYED" if export else "REPORT_SNAPSHOT_REQUEST_REPLAYED",
                    entity_type="task",
                    entity_id=task.task_id,
                    course_id=task.course_id,
                    result="REPLAYED",
                    detail=f"entity=task;task_id={task.task_id};report_type={report_type};result=REPLAYED",
                )
                return CreatedReportTask(task=task, replay=True)
            connection.execute(
                """
                INSERT INTO sgi_task_queue (
                    task_id, task_type, idempotency_key, status, priority, attempt_count,
                    max_attempts, next_attempt_at, timeout_seconds, correlation_id,
                    related_entity_type, related_entity_id, course_id, metadata,
                    created_at, updated_at, failure_generation, created_by_user_id,
                    failure_recoverable, execution_generation
                ) VALUES (%s,%s,%s,'PENDING',100,0,3,%s,3600,%s,%s,%s,%s,%s,%s,%s,0,%s,FALSE,0)
                """,
                (task_id, task_type.value, f"sgi:{operation}:{actor.user_id}:{idempotency_key}", now, task_id,
                 "report_export" if export else "report_execution", resource_id,
                 normalized.get("course_id"), Jsonb({
                     "report_type": report_type,
                     "cost_classification": {
                         "route": "WORKER_PREVENTIVE",
                         "materialization": "INTEGRAL_STREAMING",
                         "aggregation": "AGGREGATED" if report_type in {"LOW_WORKLOAD_STUDENTS", "HOURS_BY_CATEGORY"} else "PAGED_SOURCE",
                         "scope": "SINGLE_COURSE" if normalized.get("course_id") else "AUTHORIZED_MULTI_COURSE",
                         "memory": "BOUNDED_CHUNKS",
                         "degradation_risk": "ELEVATED" if export or report_type in {"LOW_WORKLOAD_STUDENTS", "HOURS_BY_CATEGORY"} else "CONTROLLED",
                     },
                 }), now, now, actor.user_id),
            )
            if export:
                filename = _export_filename(report_type, now)
                connection.execute(
                    """INSERT INTO sgi_report_exports
                    (export_id,task_id,requested_by_user_id,report_type,schema_version,sanitization_version,
                     client_idempotency_key,request_fingerprint,normalized_filters,filters_digest,scope_digest,
                     order_definition,reference_at,logical_filename,content_type,created_at)
                    VALUES (%s,%s,%s,%s,'csv-v1','csv-formula-v1',%s,%s,%s,%s,%s,%s,%s,%s,'text/csv; charset=utf-8',%s)""",
                    (resource_id, task_id, actor.user_id, report_type, idempotency_key, fingerprint,
                     Jsonb(normalized), _digest(normalized), _digest(scope), Jsonb(definition["order"]), now, filename, now),
                )
                course_table, key = "sgi_report_export_courses", "export_id"
            else:
                connection.execute(
                    """INSERT INTO sgi_report_executions
                    (execution_id,task_id,requested_by_user_id,report_type,schema_version,
                     client_idempotency_key,request_fingerprint,normalized_filters,filters_digest,scope_digest,
                     order_definition,reference_at,snapshot_version,created_at)
                    VALUES (%s,%s,%s,%s,'snapshot-v1',%s,%s,%s,%s,%s,%s,%s,'ndjson-chunks-v1',%s)""",
                    (resource_id, task_id, actor.user_id, report_type, idempotency_key, fingerprint,
                     Jsonb(normalized), _digest(normalized), _digest(scope), Jsonb(definition["order"]), now, now),
                )
                course_table, key = "sgi_report_execution_courses", "execution_id"
            with connection.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO {course_table} ({key},course_id) VALUES (%s,%s)",
                    [(resource_id, item) for item in scope],
                )
            connection.commit()
            task = self._task(connection, task_id)
        assert task is not None
        self._audit_user(
            actor,
            action_type="REPORT_EXPORT_REQUESTED" if export else "REPORT_SNAPSHOT_REQUESTED",
            entity_type="task",
            entity_id=task.task_id,
            course_id=task.course_id,
            result="ACCEPTED",
            detail=f"entity=task;task_id={task.task_id};report_type={report_type};schema={'csv-v1' if export else 'snapshot-v1'};result=ACCEPTED",
        )
        return CreatedReportTask(task=task, replay=False)

    def execute(self, task: Task) -> bool:
        record = self._record(task)
        export = task.task_type is TaskType.GENERATE_REPORT_CSV
        started = time.monotonic()
        self._audit_system(
            action_type="REPORT_GENERATION_STARTED",
            entity_type="task",
            entity_id=task.task_id,
            course_id=task.course_id,
            result="RUNNING",
            correlation_id=task.correlation_id,
            detail=f"entity=task;task_id={task.task_id};report_type={record['report_type']};schema={'csv-v1' if export else 'snapshot-v1'};result=RUNNING",
        )
        structured_log(
            component="report_worker",
            operation="REPORT_GENERATION",
            result="RUNNING",
            correlation_id=task.correlation_id,
            task_id=task.task_id,
            report_type=record["report_type"],
            attempt_count=task.attempt_count,
            queue_wait_ms=max(0, int((datetime.now(UTC) - task.created_at).total_seconds() * 1000)),
        )
        try:
            actor = self._accounts.get(str(record["requested_by_user_id"]))
            if actor is None or not actor.active:
                raise ReportJobError("Autoridade revogada.", code="AUTHORIZATION_REVOKED", status=403)
            capabilities = self._reports.capabilities(actor.user_id)
            dashboard = record["report_type"] in ASYNC_DASHBOARD_TYPES
            required = (
                {Capability.VIEW_DASHBOARDS}
                if dashboard
                else (
                    {Capability.VIEW_OPERATIONAL_REPORTS, Capability.EXPORT_DATA}
                    if export
                    else {Capability.VIEW_OPERATIONAL_REPORTS}
                )
            )
            if not required.issubset(capabilities) or (
                export and not self._export_actor_eligible(actor)
            ):
                raise ReportJobError("Autoridade revogada.", code="AUTHORIZATION_REVOKED", status=403)
            expected_courses = tuple(record["course_ids"])
            current_courses = self._reports.authorize(
                actor,
                Capability.VIEW_DASHBOARDS
                if dashboard
                else Capability.VIEW_OPERATIONAL_REPORTS,
                course_id=record["normalized_filters"].get("course_id"),
            )
            scope_is_current = (
                set(expected_courses).issubset(current_courses)
                if dashboard
                else tuple(sorted(current_courses)) == expected_courses
            )
            if not scope_is_current:
                raise ReportJobError("Escopo de curso revogado.", code="COURSE_SCOPE_REVOKED", status=403)
            if not export:
                self._reset_incomplete_snapshot(task, str(record["resource_id"]))
            elapsed = lambda: max(0, int((time.monotonic() - started) * 1000))
            completed = self._execute_export(task, actor, record, elapsed) if export else self._execute_snapshot(task, actor, record, elapsed)
        except (ReportAuthorizationError, ReportResourceNotFoundError) as exc:
            failure = ReportJobError("Autoridade revogada.", code="AUTHORIZATION_REVOKED", status=403)
            self._audit_generation_failure(task, failure)
            raise failure from exc
        except InvalidReportQueryError as exc:
            failure = ReportJobError("Consulta inválida.", code="INVALID_QUERY", status=422)
            self._audit_generation_failure(task, failure)
            raise failure from exc
        except ArtifactIntegrityError as exc:
            failure = ReportJobError("Integridade do artefato não confirmada.", code="RESULT_INTEGRITY_FAILURE", status=409)
            self._audit_generation_failure(task, failure)
            raise failure from exc
        except Exception as exc:
            self._audit_generation_failure(task, exc)
            raise
        if completed:
            self._audit_system(
                action_type="REPORT_GENERATION_COMPLETED",
                entity_type="task",
                entity_id=task.task_id,
                course_id=task.course_id,
                result="SUCCEEDED",
                correlation_id=task.correlation_id,
                detail=f"entity=task;task_id={task.task_id};report_type={record['report_type']};duration_ms={elapsed()};result=SUCCEEDED",
            )
            if export:
                self._audit_system(
                    action_type="CSV_GENERATED",
                    entity_type="task",
                    entity_id=task.task_id,
                    course_id=task.course_id,
                    result="SUCCEEDED",
                    correlation_id=task.correlation_id,
                    detail=f"entity=task;task_id={task.task_id};report_type={record['report_type']};schema=csv-v1;result=SUCCEEDED",
                )
        return completed

    def task_view(self, actor: UserAccount, task_id: str) -> dict[str, Any]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            task = self._task(connection, task_id)
        if task is None:
            raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
        if task.task_type in {TaskType.GENERATE_REPORT_SNAPSHOT, TaskType.GENERATE_REPORT_CSV}:
            record = self._record(task)
            if not self._can_access(actor, task):
                raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
            self._reauthorize(actor, record, export=task.task_type is TaskType.GENERATE_REPORT_CSV)
        payload = self.task_payload(task)
        if str(task.metadata.get("report_type") or "") in ASYNC_DASHBOARD_TYPES:
            payload["reprocessable"] = bool(payload["reprocessable"]) and (
                Capability.REPROCESS_TASKS in self._reports.capabilities(actor.user_id)
            )
        return payload

    def task_payload(self, task: Task) -> dict[str, Any]:
        report_type = str(task.metadata.get("report_type") or "")
        if report_type in ADVANCED_REPORT_TYPES:
            public_state = task.status.value
            progress = (
                {
                    "current": task.progress_current,
                    "total": task.progress_total,
                    "unit": task.progress_unit,
                }
                if task.progress_current is not None
                else None
            )
            return {
                "task_id": task.task_id,
                "task_type": task.task_type.value,
                "status": public_state,
                "state": public_state,
                "correlation_id": task.correlation_id,
                "progress": progress,
                "failure": (
                    {
                        "code": task.failure_code or "TASK_FAILED",
                        "message": "O processamento falhou. Tente novamente se a capacidade estiver disponível.",
                        "correlation_id": task.correlation_id,
                    }
                    if task.status is TaskStatus.FAILED_FINAL
                    else None
                ),
                "cancellable": task.is_cancellable,
                "reprocessable": task.is_reprocessable,
                "result": (
                    {
                        "kind": task.result_kind.value,
                        "href": (
                            f"/api/academic/reports/exports/{task.task_id}/download"
                            if task.result_kind.value == "CSV_EXPORT"
                            else f"/api/academic/reports/jobs/{task.task_id}/result"
                        ),
                    }
                    if task.result_kind and task.result_reference
                    else None
                ),
            }
        dashboard = report_type in ASYNC_DASHBOARD_TYPES
        public_state = dashboard_public_state(task) if dashboard else task.status.value
        progress = (
            {
                "current": task.progress_current,
                "total": task.progress_total,
                "unit": task.progress_unit,
            }
            if task.progress_current is not None
            else None
        )
        if dashboard and public_state in {"QUEUED", "RUNNING", "CANCEL_REQUESTED"} and progress is None:
            progress = {"current": 0, "total": None, "unit": "ROWS"}
        payload = {
            "task_id": task.task_id, "task_type": task.task_type.value,
            "status": public_state, "state": public_state,
            "course_id": task.course_id, "created_by_user_id": task.created_by_user_id,
            "created_at": _json_default(task.created_at), "started_at": _json_default(task.started_at) if task.started_at else None,
            "finished_at": _json_default(task.completed_at or task.failed_at) if (task.completed_at or task.failed_at) else None,
            "attempt_count": task.attempt_count, "max_attempts": task.max_attempts,
            "correlation_id": task.correlation_id, "failure_code": task.failure_code,
            "failure_recoverable": task.failure_recoverable, "cancellable": task.is_cancellable,
            "reprocessable": (
                public_state in {"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"}
                if dashboard else task.is_reprocessable
            ),
            "progress": progress,
            "result": (
                {
                    "kind": task.result_kind.value,
                    "href": (
                        f"/api/academic/reports/exports/{task.task_id}/download"
                        if task.result_kind.value == "CSV_EXPORT"
                        else f"/api/academic/reports/jobs/{task.task_id}/result"
                    ),
                }
                if task.result_kind and task.result_reference
                else None
            ),
        }
        if dashboard and public_state == "FAILED":
            payload["failure"] = {
                "code": task.failure_code or "TASK_FAILED",
                "message": "O processamento falhou. Tente reprocessar se a capacidade estiver disponível.",
                "correlation_id": task.correlation_id,
            }
        elif dashboard and public_state in {"CANCELLED", "EXPIRED"}:
            payload["reason"] = {
                "code": "TASK_CANCELLED" if public_state == "CANCELLED" else "TASK_EXPIRED",
                "message": (
                    "A tarefa foi cancelada."
                    if public_state == "CANCELLED"
                    else "O prazo configurado para a tarefa expirou."
                ),
            }
        if dashboard and task.status is TaskStatus.RETRY_SCHEDULED:
            payload["retry"] = {
                "scheduled": True,
                "attempt_count": task.attempt_count,
                "max_attempts": task.max_attempts,
                "next_attempt_at": _json_default(task.next_attempt_at),
            }
        if task.task_type is TaskType.GENERATE_REPORT_CSV:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                export = connection.execute(
                    "SELECT expires_at,discarded_at FROM sgi_report_exports WHERE task_id=%s",
                    (task.task_id,),
                ).fetchone()
            if export is not None:
                expires_at = export["expires_at"]
                payload["export"] = {
                    "expires_at": _json_default(expires_at) if expires_at else None,
                    "expired": bool(export["discarded_at"] is not None or (expires_at is not None and datetime.now(UTC) >= expires_at)),
                }
                if payload["export"]["expired"]:
                    payload["result"] = None
        return payload

    def dashboard_request_payload(
        self, task: Task, actor: UserAccount
    ) -> dict[str, Any]:
        record = self._record(task)
        if record["report_type"] not in ASYNC_DASHBOARD_TYPES:
            raise ReportJobError("Tipo de dashboard inválido.", code="INVALID_QUERY", status=422)
        dashboard_type = (
            "VALIDATOR" if record["report_type"] == "VALIDATOR_DASHBOARD" else "ADMIN"
        )
        reference_at = _json_default(record["reference_at"])
        task_payload = self.task_payload(record["task"])
        task_payload["reprocessable"] = bool(task_payload["reprocessable"]) and (
            Capability.REPROCESS_TASKS in self._reports.capabilities(actor.user_id)
        )
        return {
            "dashboard_type": dashboard_type,
            "reference_at": reference_at,
            "query_definition": {
                "filters": record["normalized_filters"],
                "scope_type": "SINGLE_COURSE" if len(record["course_ids"]) == 1 else "MULTI_COURSE",
                "course_ids": record["course_ids"],
                "reference_at": reference_at,
            },
            "task_id": task.task_id,
            "correlation_id": task.correlation_id,
            "state": task_payload["state"],
            "progress": task_payload["progress"],
            "failure": task_payload.get("failure"),
            "reason": task_payload.get("reason"),
            "task": task_payload,
        }

    def snapshot_page(self, actor: UserAccount, task_id: str, *, page_size: int, cursor: str | None) -> tuple[int, dict[str, Any]]:
        if not 1 <= page_size <= 100:
            raise ReportJobError("page_size deve estar entre 1 e 100.", code="INVALID_QUERY", status=422)
        record = self._record_by_task(task_id, export=False)
        task = record["task"]
        if not self._can_access(actor, task):
            raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
        self._reauthorize(actor, record, export=False)
        if task.status is not TaskStatus.SUCCEEDED:
            if task.is_terminal:
                raise ReportJobError("Tarefa não possui resultado.", code="TASK_HAS_NO_RESULT", status=409)
            return 202, {"task": self.task_payload(task), "items": []}
        if record["report_type"] in ASYNC_DASHBOARD_TYPES:
            items = self._snapshot_items(record["resource_id"], task.execution_generation, 0, 2)
            if len(items) != 1 or not isinstance(items[0], dict):
                raise ReportJobError("Integridade do dashboard não confirmada.", code="RESULT_INTEGRITY_FAILURE", status=409)
            task_payload = self.task_payload(task)
            return 200, {
                **items[0],
                "task_id": task.task_id,
                "state": task_payload["state"],
                "progress": task_payload["progress"],
                "failure": task_payload.get("failure"),
                "reason": task_payload.get("reason"),
                "task": task_payload,
            }
        if record["report_type"] in ADVANCED_REPORT_TYPES:
            return self._advanced_snapshot_page(
                actor,
                record,
                task,
                page_size=page_size,
                cursor=cursor,
            )
        offset = 0
        if cursor:
            try:
                payload = decode_cursor(cursor)
                expected = {"actor", "execution_id", "generation", "schema", "page_size", "offset", "scope_digest"}
                if set(payload) != expected or payload["actor"] != actor.user_id or payload["execution_id"] != record["resource_id"] or payload["generation"] != task.execution_generation or payload["schema"] != "snapshot-v1" or payload["page_size"] != page_size or payload["scope_digest"] != record["scope_digest"]:
                    raise ValueError
                offset = int(payload["offset"])
            except (InvalidReportQueryError, ValueError, TypeError):
                raise ReportJobError("Cursor inválido.", code="INVALID_CURSOR", status=400) from None
        items = self._snapshot_items(record["resource_id"], task.execution_generation, offset, page_size + 1)
        expected = min(page_size + 1, max(0, int(record["row_count"] or 0) - offset))
        if len(items) != expected:
            raise ReportJobError("Integridade do snapshot não confirmada.", code="RESULT_INTEGRITY_FAILURE", status=409)
        has_more = len(items) > page_size
        items = items[:page_size]
        next_cursor = encode_cursor({"actor": actor.user_id, "execution_id": record["resource_id"], "generation": task.execution_generation, "schema": "snapshot-v1", "page_size": page_size, "offset": offset + len(items), "scope_digest": record["scope_digest"]}) if has_more else None
        return 200, {**record["result_metadata"], "items": items, "page": {"page_size": page_size, "has_more": has_more, "next_cursor": next_cursor}, "task": self.task_payload(task)}

    def _advanced_snapshot_page(
        self,
        actor: UserAccount,
        record: dict[str, Any],
        task: Task,
        *,
        page_size: int,
        cursor: str | None,
    ) -> tuple[int, dict[str, Any]]:
        row_count = int(record["row_count"] or 0)
        items = self._snapshot_items(
            record["resource_id"],
            task.execution_generation,
            0,
            max(row_count, 1),
        )
        if len(items) != row_count:
            raise ReportJobError(
                "Integridade do snapshot não confirmada.",
                code="RESULT_INTEGRITY_FAILURE",
                status=409,
            )

        report_type = str(record["report_type"])

        def item_key(item: dict[str, Any]) -> tuple[Any, ...]:
            if report_type == "PROJECT_HOURS":
                return (item.get("approved_hours"), str(item["project_name"]))
            if report_type == "DIST_REFERENCE_SEMESTER":
                return (str(item["reference_semester"]),)
            return (str(item["scholarship_condition"]),)

        start = 0
        if cursor:
            try:
                payload = decode_cursor(cursor)
                expected = {
                    "actor", "execution_id", "generation", "schema", "report_type",
                    "filters_digest", "scope_digest", "reference_at", "page_size",
                    "key_schema", "last_key",
                }
                if set(payload) != expected:
                    raise ValueError
                if (
                    payload["actor"] != actor.user_id
                    or payload["execution_id"] != record["resource_id"]
                    or payload["generation"] != task.execution_generation
                    or payload["schema"] != "snapshot-keyset-v1"
                    or payload["report_type"] != report_type
                    or payload["filters_digest"] != record["filters_digest"]
                    or payload["scope_digest"] != record["scope_digest"]
                    or payload["reference_at"] != _json_default(record["reference_at"])
                    or payload["page_size"] != page_size
                    or payload["key_schema"] != f"{report_type}:v1"
                ):
                    raise ValueError
                last_key = payload["last_key"]
                if report_type == "PROJECT_HOURS":
                    if set(last_key) != {"approved_hours", "project_name"}:
                        raise ValueError
                    target_key = (last_key["approved_hours"], str(last_key["project_name"]))
                elif report_type == "DIST_REFERENCE_SEMESTER":
                    if set(last_key) != {"reference_semester"}:
                        raise ValueError
                    target_key = (str(last_key["reference_semester"]),)
                else:
                    if set(last_key) != {"scholarship_condition"}:
                        raise ValueError
                    target_key = (str(last_key["scholarship_condition"]),)
                match = next((index for index, item in enumerate(items) if item_key(item) == target_key), None)
                if match is None:
                    raise ValueError
                start = match + 1
            except (InvalidReportQueryError, TypeError, ValueError, KeyError):
                raise ReportJobError("Cursor inválido.", code="INVALID_CURSOR", status=400) from None

        page_items = items[start : start + page_size]
        has_more = start + len(page_items) < len(items)
        next_cursor = None
        if has_more and page_items:
            last = item_key(page_items[-1])
            if report_type == "PROJECT_HOURS":
                last_key = {"approved_hours": last[0], "project_name": last[1]}
            elif report_type == "DIST_REFERENCE_SEMESTER":
                last_key = {"reference_semester": last[0]}
            else:
                last_key = {"scholarship_condition": last[0]}
            next_cursor = encode_cursor(
                {
                    "actor": actor.user_id,
                    "execution_id": record["resource_id"],
                    "generation": task.execution_generation,
                    "schema": "snapshot-keyset-v1",
                    "report_type": report_type,
                    "filters_digest": record["filters_digest"],
                    "scope_digest": record["scope_digest"],
                    "reference_at": _json_default(record["reference_at"]),
                    "page_size": page_size,
                    "key_schema": f"{report_type}:v1",
                    "last_key": last_key,
                }
            )
        return 200, {
            **record["result_metadata"],
            "items": page_items,
            "page": {
                "page_size": page_size,
                "has_more": has_more,
                "next_cursor": next_cursor,
            },
            "task": self.task_payload(task),
        }

    def download(self, actor: UserAccount, task_id: str) -> tuple[Iterator[bytes], dict[str, str]]:
        try:
            record = self._record_by_task(task_id, export=True)
            task = record["task"]
            if not self._can_access(actor, task):
                raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
            self._reauthorize(actor, record, export=True)
            if task.status is not TaskStatus.SUCCEEDED:
                raise ReportJobError("Exportação ainda não está pronta.", code="EXPORT_NOT_READY", status=409)
            now = datetime.now(UTC)
            if record["discarded_at"] is not None or record["expires_at"] is None or now >= record["expires_at"]:
                raise ReportJobError("Exportação expirada.", code="EXPORT_EXPIRED", status=410)
            if not self._storage.verify(record["object_reference"], sha256=record["sha256"], size_bytes=record["size_bytes"]):
                raise ReportJobError("Integridade da exportação não confirmada.", code="RESULT_INTEGRITY_FAILURE", status=409)
        except ReportJobError as exc:
            self._audit_user(
                actor,
                action_type="REPORT_DOWNLOAD_DENIED",
                entity_type="task",
                entity_id=task_id,
                result="DENIED",
                detail=f"entity=task;task_id={task_id};reason={exc.code};result=DENIED",
            )
            raise
        self._audit_user(
            actor,
            action_type="REPORT_DOWNLOAD_ALLOWED",
            entity_type="task",
            entity_id=task_id,
            course_id=task.course_id,
            result="ALLOWED",
            detail=f"entity=task;task_id={task_id};schema=csv-v1;result=ALLOWED",
        )
        return self._storage.iter_bytes(record["object_reference"]), {
            "Content-Type": record["content_type"],
            "Content-Disposition": f'attachment; filename="{record["logical_filename"]}"',
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
        }

    def _execute_snapshot(self, task: Task, actor: UserAccount, record: dict[str, Any], elapsed: Any) -> bool:
        row_count, chunk_index, first_offset = 0, 0, 0
        manifest: dict[str, Any] | None = None
        if not self._heartbeat(task, 0):
            return False
        for items, current_manifest in self._pages(actor, record):
            manifest = manifest or current_manifest
            if not items:
                continue
            writer = self._storage.begin("snapshot")
            try:
                for item in items:
                    writer.write(_canonical(_public(item)) + b"\n")
                artifact = writer.finalize()
            except Exception:
                writer.abort()
                raise
            if not self._storage.verify(artifact.reference, sha256=artifact.sha256, size_bytes=artifact.size_bytes):
                raise ReportJobError("Chunk não verificável.", code="STORAGE_INTEGRITY_FAILURE", status=500)
            if not self._register_chunk(task, record["resource_id"], chunk_index, first_offset, len(items), artifact):
                self._storage.delete(artifact.reference)
                return False
            row_count += len(items)
            first_offset += len(items)
            chunk_index += 1
        return self._complete_snapshot(task, record["resource_id"], row_count, manifest or {}, elapsed())

    def _execute_export(self, task: Task, actor: UserAccount, record: dict[str, Any], elapsed: Any) -> bool:
        definition = REPORT_DEFINITIONS[record["report_type"]]
        headers = definition["headers"]
        writer = self._storage.begin("export")
        row_count = 0
        try:
            writer.write(_csv_line(headers, headers))
            if not self._heartbeat(task, 0):
                writer.abort()
                return False
            for items, manifest in self._pages(actor, record):
                for item in items:
                    flat = self._flatten(record["report_type"], _public(item), manifest)
                    writer.write(_csv_line([flat.get(header) for header in headers], headers))
                    row_count += 1
                if not self._heartbeat(task, row_count):
                    writer.abort()
                    return False
            artifact = writer.finalize()
        except Exception:
            writer.abort()
            raise
        if not self._storage.verify(artifact.reference, sha256=artifact.sha256, size_bytes=artifact.size_bytes):
            raise ReportJobError("Artefato não verificável.", code="STORAGE_INTEGRITY_FAILURE", status=500)
        if not self._complete_export(task, record["resource_id"], row_count, artifact, elapsed()):
            self._storage.delete(artifact.reference)
            return False
        return True

    def _pages(self, actor: UserAccount, record: dict[str, Any]):
        report_type, filters = record["report_type"], dict(record["normalized_filters"])
        reference_at, course_ids = record["reference_at"], tuple(record["course_ids"])
        if report_type in ASYNC_DASHBOARD_TYPES:
            if self._dashboard_service is None:
                raise ReportJobError("Serviço de dashboard indisponível.", code="DASHBOARD_SERVICE_UNAVAILABLE", status=500)
            dashboard_type = "VALIDATOR" if report_type == "VALIDATOR_DASHBOARD" else "ADMIN"
            envelope = self._dashboard_service.build(
                actor,
                dashboard_type=dashboard_type,
                filters=filters,
                course_ids=course_ids,
                reference_at=reference_at,
            )
            yield [envelope], {
                "dashboard_type": dashboard_type,
                "reference_at": envelope["reference_at"],
                "query_definition": envelope["query_definition"],
            }
            return
        cursor: str | None = None
        while True:
            if report_type == "STUDENT_HOURS_SCOPED":
                envelope = self._reports.hours(actor, student_id=filters["student_id"], course_id=filters["course_id"], filters={k: v for k, v in filters.items() if k not in {"student_id"}}, course_ids=course_ids, page_size=100, cursor=cursor, reference_at=reference_at)
                items = envelope["items"]
                manifest = {key: _public(value) for key, value in envelope.items() if key not in {"items", "page"}}
                has_more, cursor = envelope["page"]["has_more"], envelope["page"]["next_cursor"]
            else:
                if report_type == "LOW_WORKLOAD_STUDENTS":
                    page = self._reports.low_workload_students(actor, filters=filters, course_ids=course_ids, page_size=100, cursor=cursor, reference_at=reference_at)
                elif report_type == "HOURS_BY_CATEGORY":
                    page = self._reports.hours_by_category(actor, filters=filters, course_ids=course_ids, page_size=100, cursor=cursor, reference_at=reference_at)
                elif report_type in ADVANCED_REPORT_TYPES:
                    public_filters = {key: value for key, value in filters.items() if key != "_measures"}
                    measures = list(filters.get("_measures", []))
                    page = self._reports.advanced_analysis(
                        actor,
                        report_type=report_type,
                        filters=public_filters,
                        measures=measures,
                        course_ids=course_ids,
                        page_size=100,
                        cursor=cursor,
                        reference_at=reference_at,
                    )
                else:
                    page = self._reports.list_report(actor, report_type, filters, course_ids, 100, cursor, REPORT_DEFINITIONS[report_type]["order"], rejected=report_type == "REJECTED_CERTIFICATES", reference_at=reference_at)
                items = page.items
                public_filters = {key: value for key, value in filters.items() if key != "_measures"}
                query_definition = {
                    "report_type": report_type,
                    "filters": public_filters,
                    "order": page.order,
                    "reference_at": _json_default(reference_at),
                }
                if report_type in ADVANCED_REPORT_TYPES:
                    query_definition["measures"] = list(filters.get("_measures", []))
                manifest = {
                    "query_definition": query_definition,
                    "metric": {"name": page.metric_name, "unit": page.metric_unit, "value": page.metric_value},
                    "availability": "ABSENT" if not items else "PRESENT",
                    "calculation_status": "INCONCLUSIVE" if any(item.get("calculation_status") == "INCONCLUSIVE" for item in items) else "COMPLETE",
                }
                has_more, cursor = page.has_more, page.next_cursor
            yield items, manifest
            if not has_more:
                break

    def _normalize(self, report_type: str, filters: dict[str, Any]) -> dict[str, Any]:
        definition = REPORT_DEFINITIONS.get(report_type)
        if definition is None:
            raise ReportJobError("report_type inválido.", code="INVALID_QUERY", status=422)
        if not isinstance(filters, dict) or set(filters) - set(definition["filters"]):
            raise ReportJobError("Filtros inválidos para o relatório.", code="INVALID_QUERY", status=422)
        result: dict[str, Any] = {}
        for field in definition["filters"]:
            value = filters.get(field)
            if field == "q":
                result[field] = normalize_text(value)
            elif field == "reference_semester":
                result[field] = normalize_semester(value)
            elif field in {"decided_from", "decided_to"}:
                if value is not None:
                    try:
                        value = date.fromisoformat(str(value)).isoformat()
                    except ValueError:
                        raise ReportJobError(f"{field} inválido.", code="INVALID_QUERY", status=422) from None
                result[field] = value
            elif field in {"realization_month", "realization_year"}:
                if value is not None:
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        raise ReportJobError(f"{field} inválido.", code="INVALID_QUERY", status=422) from None
                    if (field == "realization_month" and not 1 <= value <= 12) or (field == "realization_year" and not 1 <= value <= 9999):
                        raise ReportJobError(f"{field} inválido.", code="INVALID_QUERY", status=422)
                result[field] = value
            elif field == "project_name":
                if value is not None:
                    if not isinstance(value, str):
                        raise ReportJobError("project_name inválido.", code="INVALID_QUERY", status=422)
                    value = value.strip()
                    if not 1 <= len(value) <= 160:
                        raise ReportJobError("project_name inválido.", code="INVALID_QUERY", status=422)
                result[field] = value
            elif field == "project_condition":
                if value is not None and value not in {"COM_PROJETO", "SEM_PROJETO", "DESCONHECIDO"}:
                    raise ReportJobError("project_condition inválido.", code="INVALID_QUERY", status=422)
                result[field] = value
            elif field == "scholarship_condition":
                if value is not None and value not in set(SCHOLARSHIP_CONDITIONS):
                    raise ReportJobError("scholarship_condition inválido.", code="INVALID_QUERY", status=422)
                result[field] = value
            else:
                result[field] = normalize_id(value, field)
        for required in definition.get("required", ()):
            if result.get(required) is None:
                raise ReportJobError(f"{required} é obrigatório.", code="INVALID_QUERY", status=422)
        if result.get("decided_from") and result.get("decided_to") and result["decided_from"] > result["decided_to"]:
            raise ReportJobError("Intervalo de decisão inválido.", code="INVALID_QUERY", status=422)
        return result

    @staticmethod
    def _normalize_measures(report_type: str, measures: list[str] | None) -> list[str]:
        if not isinstance(measures, list) or not measures or len(measures) > len(ANALYTICAL_MEASURES):
            raise ReportJobError("measures deve conter uma ou mais medidas.", code="INVALID_QUERY", status=422)
        if any(not isinstance(measure, str) for measure in measures) or len(set(measures)) != len(measures):
            raise ReportJobError("measures contém valores duplicados ou inválidos.", code="INVALID_QUERY", status=422)
        if any(measure not in ANALYTICAL_MEASURES for measure in measures):
            raise ReportJobError("measure desconhecida.", code="INVALID_QUERY", status=422)
        if report_type in {"PROJECT_HOURS", "SCHOLARSHIP_HOURS"} and not any(
            measure in {"declared_hours", "calculated_hours", "approved_hours"} for measure in measures
        ):
            raise ReportJobError("A análise exige ao menos uma medida de horas.", code="INVALID_QUERY", status=422)
        if report_type == "PROJECT_HOURS" and "approved_hours" not in measures:
            raise ReportJobError("approved_hours é obrigatório para PROJECT_HOURS.", code="INVALID_QUERY", status=422)
        return list(measures)

    def _record(self, task: Task) -> dict[str, Any]:
        return self._record_by_task(task.task_id, export=task.task_type is TaskType.GENERATE_REPORT_CSV)

    def _record_by_task(self, task_id: str, *, export: bool) -> dict[str, Any]:
        table = "sgi_report_exports" if export else "sgi_report_executions"
        id_name = "export_id" if export else "execution_id"
        course_table = "sgi_report_export_courses" if export else "sgi_report_execution_courses"
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(f"SELECT * FROM {table} WHERE task_id=%s", (task_id,)).fetchone()
            task = self._task(connection, task_id)
            if row is None or task is None:
                raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
            courses = connection.execute(f"SELECT course_id FROM {course_table} WHERE {id_name}=%s ORDER BY course_id", (row[id_name],)).fetchall()
        result = dict(row)
        result["resource_id"] = str(row[id_name])
        result["course_ids"] = [str(item["course_id"]) for item in courses]
        result["task"] = task
        return result

    def _reauthorize(self, actor: UserAccount, record: dict[str, Any], *, export: bool) -> None:
        grants = self._reports.capabilities(actor.user_id)
        dashboard = record["report_type"] in ASYNC_DASHBOARD_TYPES
        required = (
            {Capability.VIEW_DASHBOARDS}
            if dashboard
            else ({Capability.VIEW_OPERATIONAL_REPORTS, Capability.EXPORT_DATA} if export else {Capability.VIEW_OPERATIONAL_REPORTS})
        )
        if not required.issubset(grants) or (export and not self._export_actor_eligible(actor)):
            raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
        try:
            current = self._reports.authorize(
                actor,
                Capability.EXPORT_DATA
                if export
                else Capability.VIEW_DASHBOARDS
                if dashboard
                else Capability.VIEW_OPERATIONAL_REPORTS,
                course_id=record["normalized_filters"].get("course_id"),
                ownership_user_id=(
                    record["normalized_filters"].get("student_id")
                    if actor.profile is UserProfile.ALUNO
                    else None
                ),
            )
        except (ReportAuthorizationError, ReportResourceNotFoundError):
            raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404) from None
        expected_scope = set(record["course_ids"])
        current_scope = set(current)
        scope_is_current = (
            expected_scope.issubset(current_scope)
            if dashboard
            else tuple(sorted(current)) == tuple(record["course_ids"])
        )
        if not scope_is_current:
            raise ReportJobError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)

    @staticmethod
    def _export_actor_eligible(actor: UserAccount) -> bool:
        return (
            actor.profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
            and is_capability_compatible(actor.profile, Capability.EXPORT_DATA)
        )

    def _can_access(self, actor: UserAccount, task: Task) -> bool:
        if str(task.metadata.get("report_type") or "") in ADVANCED_REPORT_TYPES:
            return task.created_by_user_id == actor.user_id
        if task.created_by_user_id == actor.user_id:
            return True
        return Capability.REPROCESS_TASKS in self._reports.capabilities(actor.user_id)

    def _task(self, connection: Any, task_id: str) -> Task | None:
        from backend.app.infrastructure.operations_repositories import _task_from_row
        row = connection.execute("SELECT * FROM sgi_task_queue WHERE task_id=%s", (task_id,)).fetchone()
        return _task_from_row(row) if row else None

    def _heartbeat(self, task: Task, current: int) -> bool:
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute("""UPDATE sgi_task_queue SET progress_current=%s,progress_unit='ROWS',lease_expires_at=%s,updated_at=%s
                WHERE task_id=%s AND status='RUNNING' AND lease_owner=%s AND lease_token=%s AND execution_generation=%s
                  AND cancel_requested_at IS NULL AND (progress_current IS NULL OR progress_current <= %s)""",
                (current, datetime.now(UTC) + timedelta(seconds=30), datetime.now(UTC), task.task_id, task.lease_owner, task.lease_token, task.execution_generation, current))
            if result.rowcount == 0:
                connection.execute(
                    """UPDATE sgi_task_queue
                       SET status='CANCELLED',lease_owner=NULL,lease_token=NULL,
                           lease_expires_at=NULL,completed_at=%s,updated_at=%s
                       WHERE task_id=%s AND status='RUNNING' AND lease_owner=%s
                         AND lease_token=%s AND execution_generation=%s
                         AND cancel_requested_at IS NOT NULL""",
                    (datetime.now(UTC), datetime.now(UTC), task.task_id, task.lease_owner, task.lease_token, task.execution_generation),
                )
            connection.commit()
        return result.rowcount == 1

    def _register_chunk(self, task: Task, execution_id: str, index: int, offset: int, count: int, artifact: Any) -> bool:
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute("""INSERT INTO sgi_report_snapshot_chunks
                (execution_id,execution_generation,chunk_index,first_row_offset,row_count,object_reference,sha256,size_bytes,created_at)
                SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s WHERE EXISTS (
                  SELECT 1 FROM sgi_task_queue WHERE task_id=%s AND status='RUNNING' AND lease_owner=%s AND lease_token=%s AND execution_generation=%s AND cancel_requested_at IS NULL)
                ON CONFLICT DO NOTHING""",
                (execution_id, task.execution_generation, index, offset, count, artifact.reference, artifact.sha256, artifact.size_bytes, datetime.now(UTC), task.task_id, task.lease_owner, task.lease_token, task.execution_generation))
            connection.commit()
        return result.rowcount == 1 and self._heartbeat(task, offset + count)

    def _reset_incomplete_snapshot(self, task: Task, execution_id: str) -> None:
        with psycopg.connect(self._dsn) as connection:
            removed = connection.execute(
                """DELETE FROM sgi_report_snapshot_chunks chunk
                   WHERE chunk.execution_id=%s AND chunk.execution_generation=%s
                     AND EXISTS (
                         SELECT 1 FROM sgi_task_queue task
                         WHERE task.task_id=%s AND task.status='RUNNING'
                           AND task.lease_owner=%s AND task.lease_token=%s
                           AND task.execution_generation=%s
                           AND task.cancel_requested_at IS NULL
                     )
                   RETURNING chunk.object_reference""",
                (execution_id, task.execution_generation, task.task_id, task.lease_owner, task.lease_token, task.execution_generation),
            ).fetchall()
            connection.commit()
        for chunk in removed:
            self._storage.delete(str(chunk[0]))

    def _complete_snapshot(self, task: Task, execution_id: str, row_count: int, manifest: dict[str, Any], duration_ms: int) -> bool:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute("""UPDATE sgi_task_queue SET status='SUCCEEDED',result_kind='REPORT_SNAPSHOT',result_reference=%s,
                    progress_current=%s,progress_total=%s,progress_unit='ROWS',lease_owner=NULL,lease_token=NULL,lease_expires_at=NULL,completed_at=%s,updated_at=%s
                WHERE task_id=%s AND status='RUNNING' AND lease_owner=%s AND lease_token=%s AND execution_generation=%s AND cancel_requested_at IS NULL""",
                (execution_id,row_count,row_count,now,now,task.task_id,task.lease_owner,task.lease_token,task.execution_generation))
            if result.rowcount == 1:
                metadata = dict(manifest)
                metadata["cost"] = {
                    "duration_ms": duration_ms,
                    "row_count": row_count,
                    "memory": "BOUNDED_CHUNKS",
                }
                connection.execute("UPDATE sgi_report_executions SET row_count=%s,result_metadata=%s,completed_at=%s WHERE execution_id=%s", (row_count,Jsonb(metadata),now,execution_id))
            connection.commit()
        if result.rowcount == 1:
            structured_log(component="report_worker", operation="REPORT_SNAPSHOT", result="SUCCEEDED", correlation_id=task.correlation_id, task_id=task.task_id, duration_ms=duration_ms, row_count=row_count)
        return result.rowcount == 1

    def _complete_export(self, task: Task, export_id: str, row_count: int, artifact: Any, duration_ms: int) -> bool:
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn) as connection:
            result = connection.execute("""UPDATE sgi_task_queue SET status='SUCCEEDED',result_kind='CSV_EXPORT',result_reference=%s,
                    progress_current=%s,progress_total=%s,progress_unit='ROWS',lease_owner=NULL,lease_token=NULL,lease_expires_at=NULL,completed_at=%s,updated_at=%s
                WHERE task_id=%s AND status='RUNNING' AND lease_owner=%s AND lease_token=%s AND execution_generation=%s AND cancel_requested_at IS NULL""",
                (export_id,row_count,row_count,now,now,task.task_id,task.lease_owner,task.lease_token,task.execution_generation))
            if result.rowcount == 1:
                connection.execute("""UPDATE sgi_report_exports SET object_reference=%s,sha256=%s,size_bytes=%s,row_count=%s,completed_at=%s,expires_at=%s WHERE export_id=%s""",
                    (artifact.reference,artifact.sha256,artifact.size_bytes,row_count,now,now+timedelta(hours=24),export_id))
                connection.execute(
                    """UPDATE sgi_task_queue SET metadata=metadata || %s
                       WHERE task_id=%s""",
                    (Jsonb({"cost_observed": {"duration_ms": duration_ms, "row_count": row_count, "size_bytes": artifact.size_bytes}}), task.task_id),
                )
            connection.commit()
        if result.rowcount == 1:
            structured_log(component="report_worker", operation="REPORT_CSV", result="SUCCEEDED", correlation_id=task.correlation_id, task_id=task.task_id, duration_ms=duration_ms, row_count=row_count, size_bytes=artifact.size_bytes)
        return result.rowcount == 1

    def _snapshot_items(self, execution_id: str, generation: int, offset: int, limit: int) -> list[dict[str, Any]]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            chunks = connection.execute("""SELECT * FROM sgi_report_snapshot_chunks WHERE execution_id=%s AND execution_generation=%s
                AND first_row_offset + row_count > %s AND first_row_offset < %s ORDER BY chunk_index""", (execution_id,generation,offset,offset+limit)).fetchall()
        items: list[dict[str, Any]] = []
        for chunk in chunks:
            if not self._storage.verify(chunk["object_reference"], sha256=chunk["sha256"], size_bytes=chunk["size_bytes"]):
                raise ReportJobError("Integridade do snapshot não confirmada.", code="RESULT_INTEGRITY_FAILURE", status=409)
            buffer = b""
            rows: list[dict[str, Any]] = []
            for block in self._storage.iter_bytes(chunk["object_reference"]):
                buffer += block
                *complete, buffer = buffer.split(b"\n")
                rows.extend(json.loads(line.decode("utf-8")) for line in complete if line)
            if buffer:
                rows.append(json.loads(buffer.decode("utf-8")))
            start = max(0, offset - int(chunk["first_row_offset"]))
            items.extend(rows[start:])
        return items[:limit]

    def maintain(self) -> None:
        """Apply only safe, idempotent report-artifact reconciliation actions."""
        for temporary in self._storage.list_temporary(older_than_seconds=3600):
            self._storage.delete_temporary(temporary)
        now = datetime.now(UTC)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            expired_dashboard_tasks = connection.execute(
                """UPDATE sgi_task_queue task
                      SET status='FAILED_FINAL', failure_code='TASK_EXPIRED',
                          failure_recoverable=FALSE, failed_at=%(now)s, updated_at=%(now)s,
                          lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL
                     FROM sgi_report_executions execution
                    WHERE execution.task_id=task.task_id
                      AND execution.report_type IN ('VALIDATOR_DASHBOARD','ADMIN_DASHBOARD')
                      AND task.status IN ('PENDING','RETRY_SCHEDULED','RUNNING')
                      AND COALESCE(task.started_at,task.created_at)
                          + task.timeout_seconds * INTERVAL '1 second' <= %(now)s
                    RETURNING task.task_id,task.correlation_id""",
                {"now": now},
            ).fetchall()
            connection.commit()
        for expired_task in expired_dashboard_tasks:
            self._audit_system(
                action_type="DASHBOARD_TASK_EXPIRED",
                entity_type="task",
                entity_id=str(expired_task["task_id"]),
                result="EXPIRED",
                correlation_id=str(expired_task["correlation_id"]),
                detail=f"entity=task;task_id={expired_task['task_id']};reason=TIMEOUT;result=EXPIRED",
            )
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            expired = connection.execute(
                """SELECT export_id,task_id,object_reference FROM sgi_report_exports
                   WHERE expires_at IS NOT NULL AND expires_at <= %s AND discarded_at IS NULL
                   ORDER BY expires_at LIMIT 100""",
                (datetime.now(UTC),),
            ).fetchall()
        for row in expired:
            reference = row["object_reference"]
            if reference:
                self._storage.delete(str(reference))
            now = datetime.now(UTC)
            with psycopg.connect(self._dsn) as connection:
                changed = connection.execute(
                    """UPDATE sgi_report_exports SET discarded_at=%s
                       WHERE export_id=%s AND discarded_at IS NULL AND expires_at <= %s""",
                    (now, row["export_id"], now),
                )
                connection.commit()
            if changed.rowcount:
                self._audit_system(
                    action_type="REPORT_EXPORT_EXPIRED",
                    entity_type="task",
                    entity_id=str(row["task_id"]),
                    result="EXPIRED",
                    detail=f"entity=task;task_id={row['task_id']};result=EXPIRED",
                )
                self._audit_system(
                    action_type="REPORT_EXPORT_DISCARDED",
                    entity_type="task",
                    entity_id=str(row["task_id"]),
                    result="DISCARDED",
                    detail=f"entity=task;task_id={row['task_id']};reason=EXPIRED;result=DISCARDED",
                )

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            stale = connection.execute(
                """SELECT chunk.execution_id,chunk.execution_generation,chunk.chunk_index,chunk.object_reference
                   FROM sgi_report_snapshot_chunks chunk
                   JOIN sgi_report_executions execution ON execution.execution_id=chunk.execution_id
                   JOIN sgi_task_queue task ON task.task_id=execution.task_id
                   WHERE chunk.execution_generation <> task.execution_generation
                      OR task.status IN ('FAILED_FINAL','CANCELLED')"""
            ).fetchall()
        for row in stale:
            self._storage.delete(str(row["object_reference"]))
            with psycopg.connect(self._dsn) as connection:
                connection.execute(
                    """DELETE FROM sgi_report_snapshot_chunks
                       WHERE execution_id=%s AND execution_generation=%s AND chunk_index=%s""",
                    (row["execution_id"], row["execution_generation"], row["chunk_index"]),
                )
                connection.commit()

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            registered = {
                str(row["object_reference"])
                for row in connection.execute(
                    """SELECT object_reference FROM sgi_report_snapshot_chunks
                       UNION SELECT object_reference FROM sgi_report_exports WHERE object_reference IS NOT NULL"""
                ).fetchall()
            }
        for namespace in ("snapshot", "export"):
            for reference in self._storage.list_objects(namespace, older_than_seconds=3600):
                if reference not in registered:
                    self._storage.delete(reference)

    def list_reconciliation_items(self) -> list[dict[str, object]]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """SELECT 'REPORT_SUCCEEDED_WITHOUT_METADATA' AS issue,task.task_id AS item_id,
                          task.related_entity_id,task.course_id,task.correlation_id
                   FROM sgi_task_queue task
                   LEFT JOIN sgi_report_executions execution ON execution.task_id=task.task_id
                   LEFT JOIN sgi_report_exports export ON export.task_id=task.task_id
                   WHERE task.task_type IN ('GENERATE_REPORT_SNAPSHOT','GENERATE_REPORT_CSV')
                     AND task.status='SUCCEEDED'
                     AND ((task.task_type='GENERATE_REPORT_SNAPSHOT' AND (execution.completed_at IS NULL OR execution.result_metadata IS NULL))
                       OR (task.task_type='GENERATE_REPORT_CSV' AND (export.completed_at IS NULL OR export.object_reference IS NULL)))
                   UNION ALL
                   SELECT 'REPORT_METADATA_WITHOUT_SUCCEEDED',task.task_id,task.related_entity_id,task.course_id,task.correlation_id
                   FROM sgi_task_queue task
                   LEFT JOIN sgi_report_executions execution ON execution.task_id=task.task_id
                   LEFT JOIN sgi_report_exports export ON export.task_id=task.task_id
                   WHERE task.status <> 'SUCCEEDED'
                     AND (execution.completed_at IS NOT NULL OR export.completed_at IS NOT NULL OR export.object_reference IS NOT NULL)
                   UNION ALL
                   SELECT 'REPORT_SNAPSHOT_MISSING_CHUNKS',task.task_id,task.related_entity_id,task.course_id,task.correlation_id
                   FROM sgi_report_executions execution
                   JOIN sgi_task_queue task ON task.task_id=execution.task_id
                   WHERE task.status='SUCCEEDED' AND execution.row_count > 0
                     AND NOT EXISTS (
                         SELECT 1 FROM sgi_report_snapshot_chunks chunk
                         WHERE chunk.execution_id=execution.execution_id
                           AND chunk.execution_generation=task.execution_generation
                     )
                   UNION ALL
                   SELECT 'EXPIRED_EXPORT_NOT_DISCARDED',task.task_id,task.related_entity_id,task.course_id,task.correlation_id
                   FROM sgi_report_exports export JOIN sgi_task_queue task ON task.task_id=export.task_id
                   WHERE export.expires_at <= NOW() AND export.discarded_at IS NULL
                   UNION ALL
                   SELECT 'STALE_SNAPSHOT_GENERATION',task.task_id,task.related_entity_id,task.course_id,task.correlation_id
                   FROM sgi_report_snapshot_chunks chunk
                   JOIN sgi_report_executions execution ON execution.execution_id=chunk.execution_id
                   JOIN sgi_task_queue task ON task.task_id=execution.task_id
                   WHERE chunk.execution_generation <> task.execution_generation
                   UNION ALL
                   SELECT 'SNAPSHOT_CHUNK_NONCONTIGUOUS',task.task_id,task.related_entity_id,task.course_id,task.correlation_id
                   FROM (
                       SELECT execution_id,execution_generation,chunk_index,first_row_offset,
                              ROW_NUMBER() OVER (PARTITION BY execution_id,execution_generation ORDER BY chunk_index)-1 AS expected_index,
                              COALESCE(SUM(row_count) OVER (PARTITION BY execution_id,execution_generation ORDER BY chunk_index ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) AS expected_offset
                       FROM sgi_report_snapshot_chunks
                   ) chunk
                   JOIN sgi_report_executions execution ON execution.execution_id=chunk.execution_id
                   JOIN sgi_task_queue task ON task.task_id=execution.task_id
                   WHERE chunk.chunk_index <> chunk.expected_index OR chunk.first_row_offset <> chunk.expected_offset
                   ORDER BY issue,item_id"""
            ).fetchall()
            chunks = connection.execute(
                """SELECT task.task_id,task.related_entity_id,task.course_id,task.correlation_id,
                          chunk.object_reference,chunk.sha256,chunk.size_bytes
                   FROM sgi_report_snapshot_chunks chunk
                   JOIN sgi_report_executions execution ON execution.execution_id=chunk.execution_id
                   JOIN sgi_task_queue task ON task.task_id=execution.task_id
                   WHERE task.status='SUCCEEDED'"""
            ).fetchall()
            exports = connection.execute(
                """SELECT task.task_id,task.related_entity_id,task.course_id,task.correlation_id,
                          export.object_reference,export.sha256,export.size_bytes
                   FROM sgi_report_exports export
                   JOIN sgi_task_queue task ON task.task_id=export.task_id
                   WHERE task.status='SUCCEEDED' AND export.discarded_at IS NULL
                     AND export.expires_at > NOW()"""
            ).fetchall()
            known_references = {
                str(row["object_reference"])
                for row in connection.execute(
                    """SELECT object_reference FROM sgi_report_snapshot_chunks
                       UNION SELECT object_reference FROM sgi_report_exports WHERE object_reference IS NOT NULL"""
                ).fetchall()
            }
        items = [dict(row) for row in rows]
        for issue, candidates in (("SNAPSHOT_CHUNK_INTEGRITY_FAILURE", chunks), ("EXPORT_OBJECT_INTEGRITY_FAILURE", exports)):
            for candidate in candidates:
                try:
                    valid = bool(candidate["object_reference"]) and self._storage.verify(
                        str(candidate["object_reference"]),
                        sha256=str(candidate["sha256"]),
                        size_bytes=int(candidate["size_bytes"]),
                    )
                except Exception:
                    valid = False
                if not valid:
                    items.append({
                        "issue": issue,
                        "item_id": str(candidate["task_id"]),
                        "related_entity_id": candidate["related_entity_id"],
                        "course_id": candidate["course_id"],
                        "correlation_id": candidate["correlation_id"],
                    })
        for temporary in self._storage.list_temporary(older_than_seconds=3600):
            items.append({
                "issue": "ORPHAN_TEMPORARY_OBJECT",
                "item_id": hashlib.sha256(temporary.encode("utf-8")).hexdigest(),
                "related_entity_id": None,
                "course_id": None,
                "correlation_id": None,
            })
        for namespace in ("snapshot", "export"):
            for reference in self._storage.list_objects(namespace, older_than_seconds=3600):
                if reference not in known_references:
                    items.append({
                        "issue": "ORPHAN_FINAL_OBJECT",
                        "item_id": reference,
                        "related_entity_id": None,
                        "course_id": None,
                        "correlation_id": None,
                    })
        return sorted(items, key=lambda item: (str(item["issue"]), str(item["item_id"])))

    def _audit_user(self, actor: UserAccount, **kwargs: Any) -> None:
        if self._audit_service is not None:
            self._audit_service.record_event(RecordAuditEventCommand(actor=AuditActor.user(actor.user_id), correlation_id=get_correlation_id(), **kwargs))

    def _audit_system(self, **kwargs: Any) -> None:
        if self._audit_service is not None:
            self._audit_service.record_event(RecordAuditEventCommand(actor=AuditActor.system(), **kwargs))

    def _audit_generation_failure(self, task: Task, exc: Exception) -> None:
        failure_code = str(getattr(exc, "code", type(exc).__name__))
        self._audit_system(
            action_type="REPORT_GENERATION_FAILED",
            entity_type="task",
            entity_id=task.task_id,
            course_id=task.course_id,
            result="FAILED",
            correlation_id=task.correlation_id,
            detail=f"entity=task;task_id={task.task_id};reason={failure_code};result=FAILED",
        )
        structured_log(
            component="report_worker",
            operation=task.task_type.value,
            result="FAILED",
            level="ERROR",
            correlation_id=task.correlation_id,
            task_id=task.task_id,
            attempt_count=task.attempt_count,
            failure_code=failure_code,
        )

    @staticmethod
    def _flatten(report_type: str, item: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
        def at(path: str, source: dict[str, Any] = item) -> Any:
            value: Any = source
            for part in path.split("."):
                if not isinstance(value, dict): return None
                value = value.get(part)
            return value
        if report_type in {"PENDING_VALIDATION", "AWAITING_IDUFF", "REJECTED_CERTIFICATES"}:
            flat = {
                "certificate_id": at("certificate_id"), "current_revision_id": at("current_revision_id"), "revision_number": at("revision_number"),
                "student_user_id": at("student.user_id"), "student_name": at("student.name"), "student_enrollment": at("student.enrollment"),
                "course_id": at("course.course_id"), "course_code": at("course.code"), "course_name": at("course.name"),
                "grade_id": at("grade.grade_id"), "grade_name": at("grade.name"), "category_id": at("category.category_id"),
                "category_nature": at("category.nature"), "category_subtype": at("category.subtype"), "activity_title": at("activity_title"),
                "declared_hours": at("declared_hours"), "reference_semester": at("reference_semester"), "docente_status": at("docente_status"),
                "institutional_status": at("institutional_status"), "submitted_at": at("submitted_at"), "decided_at": at("decided_at"),
            }
            if report_type == "REJECTED_CERTIFICATES":
                flat.update({"rejection_justification": at("rejection.justification"), "rejection_author_user_id": at("rejection.author.user_id"), "rejection_author_name": at("rejection.author.name"), "rejection_decided_at": at("rejection.decided_at"), "rejection_metadata_status": at("rejection.metadata_status")})
            return flat
        if report_type == "STUDENT_HOURS_SCOPED":
            summary = manifest.get("summary", {})
            student, course = manifest.get("student", {}), manifest.get("course", {})
            return {"student_user_id": student.get("user_id"), "student_name": student.get("name"), "student_enrollment": student.get("enrollment"),
                "course_id": course.get("course_id"), "course_code": course.get("code"), "course_name": course.get("name"),
                "summary_calculation_status": summary.get("calculation_status"), "summary_declared_hours": summary.get("declared_hours"), "summary_calculated_hours": summary.get("calculated_hours"), "summary_approved_hours": summary.get("approved_hours"),
                "summary_awaiting_iduff_hours": summary.get("institutional", {}).get("awaiting_iduff_hours"), "summary_confirmed_hours": summary.get("institutional", {}).get("confirmed_hours"), "summary_limitations_json": summary.get("limitations"),
                "certificate_id": at("certificate_id"), "revision_id": at("revision_id"), "category_id": at("category.category_id"), "category_nature": at("category.nature"), "category_subtype": at("category.subtype"),
                "declared_hours": at("declared_hours"), "calculated_hours": at("calculated_hours"), "approved_hours": at("approved_hours"), "docente_status": at("docente_status"), "institutional_status": at("institutional_status"),
                "rule_version_id": at("rule_snapshot.version_id"), "rule_checksum": at("rule_snapshot.checksum"), "submitted_at": at("submitted_at")}
        if report_type == "LOW_WORKLOAD_STUDENTS":
            return {"student_user_id": at("student.user_id"), "student_name": at("student.name"), "student_enrollment": at("student.enrollment"), "course_id": at("course.course_id"), "course_code": at("course.code"), "course_name": at("course.name"), "grade_id": at("grade.grade_id"), "grade_name": at("grade.name"), "target_rule_version_id": at("target_rule.version_id"), "target_rule_version_number": at("target_rule.version_number"), "target_rule_checksum": at("target_rule.checksum"), "contributing_rule_versions_json": at("contributing_rule_versions"), "criterion_basis": at("criterion.basis"), "minimum_required_hours": at("criterion.minimum_required_hours"), "observed_approved_hours": at("criterion.observed_approved_hours"), "missing_hours": at("criterion.missing_hours"), "declared_hours": at("totals.declared_hours"), "calculated_hours": at("totals.calculated_hours"), "approved_hours": at("totals.approved_hours"), "classification": at("classification"), "limitations_json": at("limitations")}
        if report_type in ADVANCED_REPORT_TYPES:
            return {
                "reference_semester": at("reference_semester"),
                "project_name": at("project_name"),
                "scholarship_condition": at("scholarship_condition"),
                "declared_hours": at("declared_hours"),
                "calculated_hours": at("calculated_hours"),
                "approved_hours": at("approved_hours"),
                "contributions_count": at("contributions_count"),
                "calculation_status": at("calculation_status"),
                "limitations_json": at("limitations"),
            }
        return {"group_course_id": at("group_key.course_id"), "group_grade_id": at("group_key.grade_id"), "group_rule_version_id": at("group_key.rule_version_id"), "group_category_id": at("group_key.category_id"), "group_subcategory_id": at("group_key.subcategory_id"), "course_code": at("course.code"), "course_name": at("course.name"), "grade_name": at("grade.name"), "rule_version_number": at("rule_snapshot.version_number"), "rule_checksum": at("rule_snapshot.checksum"), "category_name": at("category.name"), "category_label_source": at("category.label_source"), "subcategory_name": at("subcategory.name"), "subcategory_label_source": at("subcategory.label_source"), "classification_status": at("classification_status"), "calculation_status": at("calculation_status"), "declared_hours": at("totals.declared_hours"), "calculated_hours": at("totals.calculated_hours"), "approved_hours": at("totals.approved_hours"), "contributions_count": at("contributions_count"), "limitations_json": at("limitations")}
