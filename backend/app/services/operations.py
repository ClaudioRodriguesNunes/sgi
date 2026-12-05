from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import uuid4

from backend.app.domain.accounts import UserAccount
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    decide_authorization,
)
from backend.app.domain.notifications import (
    NotificationChannel,
    NotificationEvent,
    NotificationEventType,
    normalize_notification_text,
)
from backend.app.domain.operations import (
    NotificationOutboxItem,
    OutboxStatus,
    Task,
    TaskStatus,
    TaskType,
    build_notification_idempotency_key,
)
from backend.app.services.academic_email import (
    ACADEMIC_EMAIL_BACKOFF_BASE_SECONDS,
    ACADEMIC_EMAIL_BACKOFF_CAP_SECONDS,
    ACADEMIC_EMAIL_DEADLINE_SECONDS,
    ACADEMIC_EMAIL_LEASE_SECONDS,
    ACADEMIC_EMAIL_MAX_ATTEMPTS,
    ACADEMIC_EMAIL_TIMEOUT_SECONDS,
    AcademicEmailMessage,
    AcademicEmailIdentityNotConfirmedError,
    AcademicEmailIdentityUnavailableError,
    AcademicEmailRecipientUnavailableError,
    AcademicEmailSender,
    GateBlockedAcademicEmailSender,
)
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.identity_confirmation import (
    ConfirmationState,
    IDENTITY_CONTRACT_VERSION,
    IdentityContractResult,
    IdentityUnavailableError,
)
from backend.app.services.observability import get_correlation_id, set_correlation_id, structured_log


class OperationalRepository(Protocol):
    def get_outbox_item(self, outbox_id: str) -> NotificationOutboxItem | None: ...

    def get_recipient_email(self, user_id: str) -> str | None: ...

    def get_task(self, task_id: str) -> Task | None: ...

    def can_access_task(self, task_id: str, user_id: str) -> bool: ...

    def cancel_task(self, task_id: str, *, requested_by_user_id: str, now: datetime | None = None) -> tuple[Task | None, bool]: ...

    def claim_due_tasks(
        self,
        *,
        worker_id: str,
        limit: int = 1,
        lease_seconds: int = ACADEMIC_EMAIL_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> list[Task]: ...

    def mark_task_succeeded(self, task: Task, *, now: datetime | None = None) -> bool: ...

    def record_academic_identity_version(
        self,
        task: Task,
        identity_version: int,
        *,
        now: datetime | None = None,
    ) -> bool: ...

    def mark_task_succeeded_and_outbox_delivered(
        self,
        task: Task,
        outbox_id: str,
        *,
        now: datetime | None = None,
    ) -> bool: ...

    def mark_task_failed_and_outbox_failed(
        self,
        task: Task,
        outbox_id: str,
        *,
        failure_code: str,
        recoverable: bool = True,
        retryable: bool = True,
        now: datetime | None = None,
    ) -> TaskStatus | None: ...

    def mark_task_failed(
        self,
        task: Task,
        *,
        failure_code: str,
        recoverable: bool = True,
        retryable: bool = True,
        now: datetime | None = None,
    ) -> TaskStatus: ...

    def list_reconciliation_items(self) -> list[dict[str, object]]: ...

    def reprocess_task(self, task_id: str, *, now: datetime | None = None) -> bool: ...

    def can_reprocess_task(self, task_id: str, user_id: str) -> bool: ...

    def list_terminal_alert_recipients(self, task: Task) -> list[str]: ...

    def append_outbox_and_task(
        self, outbox_item: NotificationOutboxItem, task: Task
    ) -> None: ...


class CurrentCapabilityRepository(Protocol):
    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]: ...


class InternalNotificationWriter(Protocol):
    def save_notification_event(self, event: NotificationEvent) -> NotificationEvent: ...


class AcademicIdentityResolver(Protocol):
    def query_contract(
        self,
        *,
        contract_version: str,
        account_id: str,
        normalized_email: str,
    ) -> IdentityContractResult: ...


class ReportTaskExecutor(Protocol):
    def execute(self, task: Task) -> bool: ...

    def maintain(self) -> None: ...

    def list_reconciliation_items(self) -> list[dict[str, object]]: ...


@dataclass(frozen=True, slots=True)
class PreparedOperationalMessage:
    outbox_item: NotificationOutboxItem
    task: Task


@dataclass(frozen=True, slots=True)
class InternalNotificationIntent:
    event_type: NotificationEventType
    related_entity_type: str
    related_entity_id: str
    course_id: str | None
    recipient_user_id: str
    title: str
    message: str
    discriminator: str | None = None
    event_reason: str | None = None
    academic_state: str | None = None
    operational_state: str | None = None
    revision_id: str | None = None
    terminal_generation: int = 0
    created_by_user_id: str | None = None


class OperationalAuthorizationError(PermissionError):
    """Raised when an actor lacks explicit operational capability."""


class OperationalTaskConflictError(RuntimeError):
    """Raised when the current durable state rejects an otherwise visible action."""


class OperationalService:
    def __init__(
        self,
        repository: OperationalRepository,
        *,
        notification_repository: InternalNotificationWriter,
        academic_email_sender: AcademicEmailSender | None = None,
        academic_identity_resolver: AcademicIdentityResolver | None = None,
        report_task_executor: ReportTaskExecutor | None = None,
        audit_service: AuditService | None = None,
        current_capability_repository: CurrentCapabilityRepository | None = None,
        # Kept as a source-compatible constructor argument for older adapters.
        # It is deliberately ignored: operational authorization is always read
        # from the persisted grant repository by user_id.
        granted_capabilities: frozenset[Capability] | None = None,
    ) -> None:
        self._repository = repository
        self._notification_repository = notification_repository
        self._academic_email_sender = academic_email_sender or GateBlockedAcademicEmailSender()
        self._academic_identity_resolver = academic_identity_resolver
        self._report_task_executor = report_task_executor
        self._audit_service = audit_service
        self._current_capability_repository = current_capability_repository
        del granted_capabilities

    def prepare_internal_notification(
        self,
        intent: InternalNotificationIntent,
        *,
        now: datetime | None = None,
        correlation_id: str | None = None,
    ) -> PreparedOperationalMessage:
        return self._prepare_notification(
            intent,
            channel=NotificationChannel.INTERNAL,
            task_type=TaskType.DELIVER_INTERNAL_NOTIFICATION,
            now=now,
            correlation_id=correlation_id,
        )

    def prepare_academic_email(
        self,
        intent: InternalNotificationIntent,
        *,
        now: datetime | None = None,
        correlation_id: str | None = None,
    ) -> PreparedOperationalMessage:
        return self._prepare_notification(
            intent,
            channel=NotificationChannel.EMAIL,
            task_type=TaskType.DELIVER_ACADEMIC_EMAIL,
            now=now,
            correlation_id=correlation_id,
        )

    def _prepare_notification(
        self,
        intent: InternalNotificationIntent,
        *,
        channel: NotificationChannel,
        task_type: TaskType,
        now: datetime | None,
        correlation_id: str | None,
    ) -> PreparedOperationalMessage:
        if channel is NotificationChannel.EMAIL and not intent.created_by_user_id:
            raise OperationalTaskConflictError(
                "A tarefa de e-mail acadêmico exige autoria da operação de origem."
            )
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        resolved_correlation = correlation_id or get_correlation_id()
        idempotency_key = build_notification_idempotency_key(
            event_type=intent.event_type,
            related_entity_id=intent.related_entity_id,
            recipient_user_id=intent.recipient_user_id,
            channel=channel,
            discriminator=intent.discriminator,
        )
        outbox_item = NotificationOutboxItem(
            outbox_id=str(uuid4()),
            event_type=intent.event_type,
            related_entity_type=intent.related_entity_type,
            related_entity_id=intent.related_entity_id,
            course_id=intent.course_id,
            recipient_user_id=intent.recipient_user_id,
            channel=channel,
            status=OutboxStatus.PENDING,
            idempotency_key=idempotency_key,
            correlation_id=resolved_correlation,
            title=normalize_notification_text(
                intent.title,
                field_name="o título da notificação",
                max_length=120,
            ),
            message=normalize_notification_text(
                intent.message,
                field_name="a mensagem da notificação",
                max_length=500,
            ),
            created_at=current_time,
            updated_at=current_time,
            event_reason=intent.event_reason,
            academic_state=intent.academic_state,
            operational_state=intent.operational_state,
            revision_id=intent.revision_id,
            terminal_generation=intent.terminal_generation,
        )
        task = Task(
            task_id=str(uuid4()),
            task_type=task_type,
            idempotency_key=f"sgi:task:{idempotency_key.removeprefix('sgi:notif:')}",
            status=TaskStatus.PENDING,
            priority=100,
            attempt_count=0,
            max_attempts=(
                ACADEMIC_EMAIL_MAX_ATTEMPTS
                if channel is NotificationChannel.EMAIL
                else 3
            ),
            next_attempt_at=current_time,
            timeout_seconds=(
                ACADEMIC_EMAIL_TIMEOUT_SECONDS
                if channel is NotificationChannel.EMAIL
                else 30
            ),
            lease_owner=None,
            lease_expires_at=None,
            correlation_id=resolved_correlation,
            related_entity_type=intent.related_entity_type,
            related_entity_id=intent.related_entity_id,
            course_id=intent.course_id,
            failure_code=None,
            metadata={
                "outbox_id": outbox_item.outbox_id,
                "event_type": intent.event_type.value,
                "revision_id": intent.revision_id or "",
                **(
                    {
                        "backoff_base_seconds": ACADEMIC_EMAIL_BACKOFF_BASE_SECONDS,
                        "backoff_cap_seconds": ACADEMIC_EMAIL_BACKOFF_CAP_SECONDS,
                    }
                    if channel is NotificationChannel.EMAIL
                    else {}
                ),
            },
            created_at=current_time,
            updated_at=current_time,
            deadline_at=(
                current_time + timedelta(seconds=ACADEMIC_EMAIL_DEADLINE_SECONDS)
                if channel is NotificationChannel.EMAIL
                else None
            ),
            failure_generation=intent.terminal_generation,
            created_by_user_id=intent.created_by_user_id,
        )
        return PreparedOperationalMessage(outbox_item=outbox_item, task=task)

    def run_worker_cycle(
        self,
        *,
        worker_id: str,
        limit: int = 10,
        lease_seconds: int = ACADEMIC_EMAIL_LEASE_SECONDS,
    ) -> int:
        if self._report_task_executor is not None:
            try:
                self._report_task_executor.maintain()
            except Exception as exc:
                structured_log(
                    component="worker",
                    operation="REPORT_ARTIFACT_MAINTENANCE",
                    result="RECONCILIATION_REQUIRED",
                    level="ERROR",
                    correlation_id=get_correlation_id(),
                    failure_code=type(exc).__name__,
                )
        tasks = self._repository.claim_due_tasks(
            worker_id=worker_id,
            limit=limit,
            lease_seconds=lease_seconds,
        )
        processed = 0
        for task in tasks:
            set_correlation_id(task.correlation_id)
            self._record_system_audit(
                action_type="TASK_STARTED",
                detail=f"entity=task;task_id={task.task_id};result=RUNNING",
                entity_type="task",
                entity_id=task.task_id,
                course_id=task.course_id,
                result="RUNNING",
                correlation_id=task.correlation_id,
            )
            try:
                published = self._execute_task(task)
            except Exception as exc:
                outbox_id = str(task.metadata.get("outbox_id", ""))
                if outbox_id:
                    status = self._repository.mark_task_failed_and_outbox_failed(
                        task,
                        outbox_id,
                        failure_code=str(getattr(exc, "code", type(exc).__name__)),
                        recoverable=bool(getattr(exc, "recoverable", True)),
                        retryable=bool(getattr(exc, "retryable", True)),
                    )
                else:
                    status = self._repository.mark_task_failed(
                        task,
                        failure_code=str(getattr(exc, "code", type(exc).__name__)),
                        recoverable=bool(getattr(exc, "recoverable", True)),
                        retryable=bool(getattr(exc, "retryable", True)),
                    )
                if status is None:
                    self._record_system_audit(
                        action_type="TASK_LEASE_LOST",
                        detail="entity=task;result=STALE_WORKER_IGNORED",
                        entity_type="task",
                        entity_id=task.task_id,
                        course_id=task.course_id,
                        result="STALE_WORKER_IGNORED",
                        correlation_id=task.correlation_id,
                    )
                    continue
                self._record_system_audit(
                    action_type=(
                        "TASK_FAILED_FINAL"
                        if status is TaskStatus.FAILED_FINAL
                        else "TASK_RETRY_SCHEDULED"
                    ),
                    detail=f"entity=task;task_id={task.task_id};result={status.value}",
                    entity_type="task",
                    entity_id=task.task_id,
                    course_id=task.course_id,
                    result=status.value,
                    correlation_id=task.correlation_id,
                )
                if (
                    status is TaskStatus.FAILED_FINAL
                    and task.task_type is not TaskType.DELIVER_ACADEMIC_EMAIL
                ):
                    try:
                        self._enqueue_terminal_failure_alerts(task)
                    except Exception as alert_exc:
                        self._record_system_audit(
                            action_type="TERMINAL_ALERT_ENQUEUE_FAILED",
                            detail=(
                                f"entity=task;task_id={task.task_id};"
                                "result=RECONCILIATION_REQUIRED"
                            ),
                            entity_type="task",
                            entity_id=task.task_id,
                            course_id=task.course_id,
                            result="RECONCILIATION_REQUIRED",
                            correlation_id=task.correlation_id,
                        )
                        structured_log(
                            component="worker",
                            operation="TERMINAL_ALERT",
                            result="RECONCILIATION_REQUIRED",
                            level="ERROR",
                            correlation_id=task.correlation_id,
                            failure_code=type(alert_exc).__name__,
                            task_id=task.task_id,
                        )
                structured_log(
                    component="worker",
                    operation=task.task_type.value,
                    result=status.value,
                    level="ERROR",
                    correlation_id=task.correlation_id,
                    failure_code=type(exc).__name__,
                    task_id=task.task_id,
                )
                continue
            if not published:
                continue
            self._record_system_audit(
                action_type="TASK_SUCCEEDED",
                detail=f"entity=task;task_id={task.task_id};result=SUCCEEDED",
                entity_type="task",
                entity_id=task.task_id,
                course_id=task.course_id,
                result="SUCCEEDED",
                correlation_id=task.correlation_id,
            )
            structured_log(
                component="worker",
                operation=task.task_type.value,
                result="SUCCEEDED",
                correlation_id=task.correlation_id,
                task_id=task.task_id,
            )
            processed += 1
        return processed

    def _enqueue_terminal_failure_alerts(self, task: Task) -> None:
        if (
            task.metadata.get("event_type")
            == NotificationEventType.INTERVENCAO_OPERACIONAL_REQUERIDA.value
        ):
            return
        revision_value = task.metadata.get("revision_id")
        revision_id = (
            revision_value
            if isinstance(revision_value, str) and revision_value
            else None
        )
        for recipient_user_id in self._repository.list_terminal_alert_recipients(task):
            prepared = self.prepare_internal_notification(
                InternalNotificationIntent(
                    event_type=NotificationEventType.INTERVENCAO_OPERACIONAL_REQUERIDA,
                    related_entity_type=task.related_entity_type or "task",
                    related_entity_id=task.related_entity_id or task.task_id,
                    course_id=task.course_id,
                    recipient_user_id=recipient_user_id,
                    title="Intervenção operacional requerida",
                    message=(
                        "Uma entrega interna vinculada ao curso atingiu falha terminal. "
                        "Consulte a reconciliação autorizada pela referência segura."
                    ),
                    discriminator=(
                        f"terminal:{task.task_id}:{task.failure_generation}"
                    ),
                    event_reason="FALHA_TERMINAL",
                    operational_state=TaskStatus.FAILED_FINAL.value,
                    revision_id=revision_id,
                    terminal_generation=task.failure_generation,
                ),
                correlation_id=task.correlation_id,
            )
            self._repository.append_outbox_and_task(
                prepared.outbox_item, prepared.task
            )

    def list_reconciliation_items(self, actor: UserAccount) -> list[dict[str, object]]:
        self._require_capability(actor, Capability.VIEW_OPERATIONAL_REPORTS)
        items = self._repository.list_reconciliation_items()
        if self._report_task_executor is not None:
            items.extend(self._report_task_executor.list_reconciliation_items())
        return sorted(items, key=lambda item: (str(item.get("issue", "")), str(item.get("item_id", ""))))

    def reprocess_task(self, actor: UserAccount, *, task_id: str) -> bool:
        self._require_capability(actor, Capability.REPROCESS_TASKS)
        if not self._repository.can_reprocess_task(task_id, actor.user_id):
            self._record_user_audit(
                actor,
                action_type="TASK_REPROCESS_DENIED",
                detail="entity=task;result=DENIED",
                entity_type="task",
                result="DENIED",
                correlation_id=get_correlation_id(),
            )
            task = self._repository.get_task(task_id)
            if task is not None and self._repository.can_access_task(task_id, actor.user_id):
                raise OperationalTaskConflictError("Tarefa não é reprocessável no estado atual.")
            raise OperationalAuthorizationError("Conta sem autoridade funcional e de curso para reprocessar a tarefa.")
        reprocessed = self._repository.reprocess_task(task_id)
        self._record_user_audit(
            actor,
            action_type="TASK_REPROCESS_REQUESTED",
            detail=f"entity=task;task_id={task_id};result={'SUCCESS' if reprocessed else 'NOT_FOUND'}",
            entity_type="task",
            entity_id=task_id,
            result="SUCCESS" if reprocessed else "NOT_FOUND",
            correlation_id=get_correlation_id(),
        )
        return reprocessed

    def get_task(self, actor: UserAccount, *, task_id: str) -> Task:
        task = self._repository.get_task(task_id)
        if task is None or not self._repository.can_access_task(task_id, actor.user_id):
            raise OperationalAuthorizationError("Tarefa não encontrada.")
        return task

    def cancel_task(self, actor: UserAccount, *, task_id: str) -> tuple[Task, bool]:
        if not self._repository.can_access_task(task_id, actor.user_id):
            raise OperationalAuthorizationError("Tarefa não encontrada.")
        task, cooperative = self._repository.cancel_task(
            task_id, requested_by_user_id=actor.user_id
        )
        if task is None:
            raise OperationalAuthorizationError("Tarefa não encontrada.")
        if not task.is_cancellable and task.status is not TaskStatus.CANCELLED and not cooperative:
            raise OperationalTaskConflictError("Tarefa não é cancelável no estado atual.")
        self._record_user_audit(
            actor,
            action_type="TASK_CANCEL_REQUESTED",
            detail=f"entity=task;task_id={task_id};result={'ACCEPTED' if cooperative else task.status.value}",
            entity_type="task",
            entity_id=task_id,
            course_id=task.course_id,
            result="ACCEPTED" if cooperative else task.status.value,
            correlation_id=get_correlation_id(),
        )
        return task, cooperative

    def require_capability(self, actor: UserAccount, capability: Capability) -> None:
        self._require_capability(actor, capability)

    def _execute_task(self, task: Task) -> bool:
        if task.task_type in {
            TaskType.GENERATE_REPORT_SNAPSHOT,
            TaskType.GENERATE_REPORT_CSV,
        }:
            if self._report_task_executor is None:
                raise RuntimeError("Report task executor is not configured.")
            return self._report_task_executor.execute(task)
        if task.task_type is TaskType.DELIVER_ACADEMIC_EMAIL:
            outbox_id = task.metadata.get("outbox_id")
            if not isinstance(outbox_id, str) or not outbox_id:
                raise RuntimeError("Missing outbox reference.")
            outbox_item = self._repository.get_outbox_item(outbox_id)
            if outbox_item is None:
                raise RuntimeError("Outbox item not found.")
            recipient_address = self._repository.get_recipient_email(
                outbox_item.recipient_user_id
            )
            if recipient_address is None:
                raise AcademicEmailRecipientUnavailableError(
                    "O endereço acadêmico não está disponível para despacho.",
                    code="RECIPIENT_ADDRESS_UNAVAILABLE",
                    retryable=False,
                )
            identity = self._revalidate_academic_identity(
                task=task,
                account_id=outbox_item.recipient_user_id,
                recipient_address=recipient_address,
            )
            self._record_system_audit(
                action_type="ACADEMIC_IDENTITY_REVALIDATED",
                detail=(
                    "entity=identity_contract;result=CONFIRMED;"
                    f"identity_version={identity.identity_version}"
                ),
                entity_type="task",
                entity_id=task.task_id,
                course_id=task.course_id,
                result="CONFIRMED",
                correlation_id=task.correlation_id,
            )
            self._academic_email_sender.send(
                AcademicEmailMessage(
                    recipient_user_id=outbox_item.recipient_user_id,
                    recipient_address=recipient_address,
                    subject=outbox_item.title,
                    body=outbox_item.message,
                    correlation_id=task.correlation_id,
                    occurrence_key=outbox_item.idempotency_key,
                )
            )
            if not self._repository.mark_task_succeeded_and_outbox_delivered(
                task,
                outbox_item.outbox_id,
            ):
                raise OperationalTaskConflictError(
                    "A posse da tarefa expirou antes da confirmação da entrega."
                )
            return True
        if task.task_type is not TaskType.DELIVER_INTERNAL_NOTIFICATION:
            raise RuntimeError("Unsupported task type.")
        outbox_id = task.metadata.get("outbox_id")
        if not isinstance(outbox_id, str) or not outbox_id:
            raise RuntimeError("Missing outbox reference.")
        outbox_item = self._repository.get_outbox_item(outbox_id)
        if outbox_item is None:
            raise RuntimeError("Outbox item not found.")
        event = NotificationEvent(
            notification_id=outbox_item.outbox_id,
            recipient_user_id=outbox_item.recipient_user_id,
            event_type=outbox_item.event_type,
            channel=outbox_item.channel,
            title=outbox_item.title,
            message=outbox_item.message,
            related_entity_type=outbox_item.related_entity_type,
            related_entity_id=outbox_item.related_entity_id,
            created_at=datetime.now(UTC),
            event_reason=outbox_item.event_reason,
            academic_state=outbox_item.academic_state,
            operational_state=outbox_item.operational_state,
            revision_id=outbox_item.revision_id,
            course_id=outbox_item.course_id,
        )
        self._notification_repository.save_notification_event(event)
        if not self._repository.mark_task_succeeded_and_outbox_delivered(
            task,
            outbox_item.outbox_id,
        ):
            raise OperationalTaskConflictError(
                "A posse da tarefa expirou antes da conclusão da notificação."
            )
        return True

    def _revalidate_academic_identity(
        self,
        *,
        task: Task | None = None,
        account_id: str,
        recipient_address: str,
    ) -> IdentityContractResult:
        resolver = self._academic_identity_resolver
        if resolver is None:
            raise AcademicEmailIdentityUnavailableError()
        normalized_address = recipient_address.strip().lower()
        try:
            first = resolver.query_contract(
                contract_version=IDENTITY_CONTRACT_VERSION,
                account_id=account_id,
                normalized_email=normalized_address,
            )
            second = resolver.query_contract(
                contract_version=IDENTITY_CONTRACT_VERSION,
                account_id=account_id,
                normalized_email=normalized_address,
            )
        except IdentityUnavailableError as exc:
            raise AcademicEmailIdentityUnavailableError() from exc
        except Exception as exc:
            raise AcademicEmailIdentityUnavailableError() from exc
        if (
            first.contract_version != IDENTITY_CONTRACT_VERSION
            or second.contract_version != IDENTITY_CONTRACT_VERSION
            or first.account_id != account_id
            or second.account_id != account_id
            or first.normalized_email != normalized_address
            or second.normalized_email != normalized_address
            or first.confirmation_state != ConfirmationState.CONFIRMADO
            or second.confirmation_state != ConfirmationState.CONFIRMADO
            or first.identity_version != second.identity_version
        ):
            raise AcademicEmailIdentityNotConfirmedError(
                "IDENTITY_REVALIDATION_MISMATCH"
                if first.identity_version != second.identity_version
                else "IDENTITY_NOT_CONFIRMED"
            )
        if task is not None:
            previous_version = task.metadata.get("identity_version")
            if previous_version is not None:
                try:
                    if int(previous_version) != second.identity_version:
                        raise AcademicEmailIdentityNotConfirmedError(
                            "IDENTITY_VERSION_CHANGED"
                        )
                except (TypeError, ValueError) as exc:
                    raise AcademicEmailIdentityUnavailableError(
                        "IDENTITY_VERSION_INVALID"
                    ) from exc
            if not self._repository.record_academic_identity_version(
                task,
                second.identity_version,
            ):
                raise OperationalTaskConflictError(
                    "A posse da tarefa expirou durante a revalidação da identidade."
                )
        return second

    def _require_capability(self, actor: UserAccount, capability: Capability) -> None:
        try:
            grants = (
                self._current_capability_repository.list_active_capabilities(actor.user_id)
                if self._current_capability_repository is not None
                else frozenset()
            )
        except Exception as exc:
            raise OperationalAuthorizationError(
                "Não foi possível confirmar as capacidades persistidas."
            ) from exc
        decision = decide_authorization(
            AuthorizationRequest(
                actor=actor,
                required_capability=capability,
                granted_capabilities=grants,
            )
        )
        if decision is AuthorizationDecision.ALLOW:
            return
        self._record_user_audit(
            actor,
            action_type="OPERATIONAL_ACCESS_DENIED",
            detail=f"entity=operational_signal;capability={capability.value};result=DENIED",
            entity_type="operational_signal",
            result="DENIED",
            correlation_id=get_correlation_id(),
        )
        raise OperationalAuthorizationError("Conta sem autorização operacional.")

    def _record_system_audit(self, **kwargs: str | None) -> None:
        if self._audit_service is None:
            return
        self._audit_service.record_event(
            RecordAuditEventCommand(actor=AuditActor.system(), **kwargs)
        )

    def _record_user_audit(self, actor: UserAccount, **kwargs: str | None) -> None:
        if self._audit_service is None:
            return
        self._audit_service.record_event(
            RecordAuditEventCommand(actor=AuditActor.user(actor.user_id), **kwargs)
        )
