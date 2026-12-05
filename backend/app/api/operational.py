from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.audit import AuditEvent
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.services.observability import get_correlation_id
from backend.app.services.operations import (
    OperationalAuthorizationError,
    OperationalService,
    OperationalTaskConflictError,
)
from backend.app.services.report_jobs import ReportJobError, ReportJobService
from backend.migrations.schema_guard import SchemaStateError, assert_schema_current, inspect_schema


router = APIRouter(tags=["operational"])


class HealthResponse(BaseModel):
    status: str
    timestamp_utc: str
    correlation_id: str


class SignalResponse(BaseModel):
    name: str
    state: str
    detail: str | None = None


class ReadinessResponse(BaseModel):
    status: str
    timestamp_utc: str
    correlation_id: str
    signals: list[SignalResponse]


class ReconciliationItemResponse(BaseModel):
    issue: str
    item_id: str
    related_entity_id: str | None
    course_id: str | None
    correlation_id: str | None


class ReprocessResponse(BaseModel):
    task_id: str
    reprocessed: bool


class CancelResponse(BaseModel):
    task: dict[str, object]
    cooperative: bool


class AuditEventResponse(BaseModel):
    event_id: str
    actor_kind: str
    actor_user_id: str | None
    occurred_at: str
    action_type: str
    detail: str
    entity_type: str | None
    entity_id: str | None
    course_id: str | None
    result: str | None
    correlation_id: str | None


def get_operational_service(request: Request) -> OperationalService:
    return request.app.state.operational_service


def get_audit_repository(request: Request) -> PostgresAuditEventRepository:
    return request.app.state.audit_repository


def _task_payload(request: Request, task, actor: UserAccount | None = None) -> dict[str, object]:
    service: ReportJobService = request.app.state.report_job_service
    if actor is not None:
        return service.task_view(actor, task.task_id)
    return service.task_payload(task)


@router.get("/operational/tasks/{task_id}")
def read_task(
    task_id: str,
    request: Request,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: OperationalService = Depends(get_operational_service),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    try:
        return _task_payload(request, service.get_task(current_account, task_id=task_id), current_account)
    except (OperationalAuthorizationError, ReportJobError) as exc:
        raise HTTPException(status_code=404, detail={"code": "RESOURCE_NOT_FOUND", "message": "Tarefa não encontrada.", "correlation_id": get_correlation_id(), "field_errors": []}, headers={"Cache-Control": "no-store"}) from exc


@router.post("/operational/tasks/{task_id}/cancel", response_model=CancelResponse)
def cancel_task(
    task_id: str,
    request: Request,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: OperationalService = Depends(get_operational_service),
) -> CancelResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        task, cooperative = service.cancel_task(current_account, task_id=task_id)
    except OperationalAuthorizationError as exc:
        raise HTTPException(status_code=404, detail={"code": "RESOURCE_NOT_FOUND", "message": "Tarefa não encontrada.", "correlation_id": get_correlation_id(), "field_errors": []}, headers={"Cache-Control": "no-store"}) from exc
    except OperationalTaskConflictError as exc:
        raise HTTPException(status_code=409, detail={"code": "TASK_NOT_CANCELLABLE", "message": str(exc), "correlation_id": get_correlation_id(), "field_errors": []}, headers={"Cache-Control": "no-store"}) from exc
    response.status_code = 202 if cooperative else 200
    return CancelResponse(
        task=_task_payload(request, task, current_account),
        cooperative=cooperative,
    )


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(
        status="OK",
        timestamp_utc=datetime.now(UTC).isoformat(),
        correlation_id=get_correlation_id(),
    )


@router.get("/operational/readiness", response_model=ReadinessResponse)
def readiness(
    request: Request,
    current_account: UserAccount = Depends(get_current_account),
    service: OperationalService = Depends(get_operational_service),
) -> ReadinessResponse:
    try:
        reconciliation = service.list_reconciliation_items(current_account)
    except OperationalAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    signals = [
        SignalResponse(name="api", state="OK"),
        _database_signal(request),
        SignalResponse(name="storage", state="OK" if hasattr(request.app.state, "evidence_storage") else "UNKNOWN"),
        SignalResponse(name="tasks", state="OK", detail=f"reconciliation_items={len(reconciliation)}"),
        SignalResponse(name="worker", state="UNKNOWN", detail="separable_entrypoint"),
        SignalResponse(name="email", state="DISABLED_BY_GATE", detail="GAT-V1-008"),
        SignalResponse(name="ocr", state="DISABLED_BY_GATE", detail="GAT-V1-009"),
        SignalResponse(name="retention", state="UNKNOWN", detail="future_scope"),
        SignalResponse(name="reports", state="UNKNOWN", detail="future_scope"),
    ]
    status = "OK" if all(signal.state == "OK" for signal in signals[:4]) else "DEGRADED"
    return ReadinessResponse(
        status=status,
        timestamp_utc=datetime.now(UTC).isoformat(),
        correlation_id=get_correlation_id(),
        signals=signals,
    )


@router.get(
    "/operational/reconciliation",
    response_model=list[ReconciliationItemResponse],
)
def list_reconciliation_items(
    current_account: UserAccount = Depends(get_current_account),
    service: OperationalService = Depends(get_operational_service),
) -> list[ReconciliationItemResponse]:
    try:
        items = service.list_reconciliation_items(current_account)
    except OperationalAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return [ReconciliationItemResponse(**item) for item in items]


@router.post("/operational/tasks/{task_id}/reprocess", response_model=ReprocessResponse, status_code=202)
def reprocess_task(
    task_id: str,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: OperationalService = Depends(get_operational_service),
) -> ReprocessResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        reprocessed = service.reprocess_task(current_account, task_id=task_id)
    except OperationalAuthorizationError as exc:
        raise HTTPException(status_code=404, detail={"code": "RESOURCE_NOT_FOUND", "message": "Tarefa não encontrada.", "correlation_id": get_correlation_id(), "field_errors": []}, headers={"Cache-Control": "no-store"}) from exc
    except OperationalTaskConflictError as exc:
        raise HTTPException(status_code=409, detail={"code": "TASK_NOT_REPROCESSABLE", "message": str(exc), "correlation_id": get_correlation_id(), "field_errors": []}, headers={"Cache-Control": "no-store"}) from exc
    if not reprocessed:
        raise HTTPException(status_code=409, detail={"code": "TASK_NOT_REPROCESSABLE", "message": "Tarefa não é reprocessável.", "correlation_id": get_correlation_id(), "field_errors": []}, headers={"Cache-Control": "no-store"})
    response.status_code = 202
    return ReprocessResponse(task_id=task_id, reprocessed=True)


@router.get("/operational/audit/{event_id}", response_model=AuditEventResponse)
def read_audit_event(
    event_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: OperationalService = Depends(get_operational_service),
    repository: PostgresAuditEventRepository = Depends(get_audit_repository),
) -> AuditEventResponse:
    try:
        service.require_capability(current_account, Capability.VIEW_AUDIT)
    except OperationalAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    event = repository.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Evento de auditoria nao encontrado.")
    if current_account.profile is UserProfile.VALIDADOR and not repository.is_course_in_current_validator_scope(
        user_id=current_account.user_id,
        course_id=event.course_id,
    ):
        raise HTTPException(status_code=404, detail="Evento de auditoria nao encontrado.")
    return _audit_event_response(event)


def _database_signal(request: Request) -> SignalResponse:
    try:
        assert_schema_current(
            request.app.state.database_dsn,
            schema=request.app.state.database_schema,
        )
        state = inspect_schema(
            request.app.state.database_dsn,
            schema=request.app.state.database_schema,
        )
    except SchemaStateError:
        return SignalResponse(name="database", state="DEGRADED", detail="schema_not_current")
    except Exception:
        return SignalResponse(name="database", state="UNKNOWN")
    return SignalResponse(name="database", state="OK", detail=f"schema_version={state.current_version}")


def _audit_event_response(event: AuditEvent) -> AuditEventResponse:
    return AuditEventResponse(
        event_id=event.event_id,
        actor_kind=event.actor.kind.value,
        actor_user_id=event.actor.user_id,
        occurred_at=event.occurred_at.isoformat(),
        action_type=event.action_type,
        detail=event.detail,
        entity_type=event.entity_type,
        entity_id=event.entity_id,
        course_id=event.course_id,
        result=event.result,
        correlation_id=event.correlation_id,
    )
