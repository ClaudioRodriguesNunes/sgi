from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.app.domain.accounts import UserAccount
from backend.app.domain.certificates import SubmittedCertificate, ValidatorCertificateDetail
from backend.app.domain.notifications import (
    InvalidNotificationEventError,
    NotificationChannel,
    NotificationEvent,
    NotificationEventType,
    normalize_notification_excerpt,
    normalize_notification_text,
)


class NotificationRepository(Protocol):
    def save_notification_event(
        self,
        event: NotificationEvent,
    ) -> NotificationEvent:
        """Persist an internal notification event."""

    def list_notification_events_by_recipient(
        self,
        recipient_user_id: str,
        *,
        course_ids: tuple[str, ...] | None = None,
        event_types: frozenset[NotificationEventType] | None = None,
    ) -> list[NotificationEvent]:
        """Return internal notification events for a recipient."""


@dataclass(frozen=True, slots=True)
class CreateNotificationEventCommand:
    recipient_user_id: str
    event_type: NotificationEventType
    title: str
    message: str
    related_entity_type: str | None = None
    related_entity_id: str | None = None
    event_reason: str | None = None
    academic_state: str | None = None
    operational_state: str | None = None
    revision_id: str | None = None
    course_id: str | None = None
    notification_id: str | None = None


class NotificationService:
    def __init__(self, repository: NotificationRepository) -> None:
        self._repository = repository

    def create_internal_event(
        self,
        command: CreateNotificationEventCommand,
    ) -> NotificationEvent:
        recipient_user_id = command.recipient_user_id.strip()
        if not recipient_user_id:
            raise InvalidNotificationEventError("Informe o destinatário da notificação.")

        event = NotificationEvent(
            notification_id=command.notification_id or str(uuid4()),
            recipient_user_id=recipient_user_id,
            event_type=command.event_type,
            channel=NotificationChannel.INTERNAL,
            title=normalize_notification_text(
                command.title,
                field_name="o título da notificação",
                max_length=120,
            ),
            message=normalize_notification_text(
                command.message,
                field_name="a mensagem da notificação",
                max_length=500,
            ),
            related_entity_type=_normalize_optional_reference(
                command.related_entity_type,
                field_name="o tipo de entidade relacionada",
                max_length=80,
            ),
            related_entity_id=_normalize_optional_reference(
                command.related_entity_id,
                field_name="o identificador da entidade relacionada",
                max_length=120,
            ),
            event_reason=_normalize_optional_reference(
                command.event_reason,
                field_name="o motivo do evento",
                max_length=2000,
            ),
            academic_state=_normalize_optional_reference(
                command.academic_state,
                field_name="o estado acadêmico",
                max_length=80,
            ),
            operational_state=_normalize_optional_reference(
                command.operational_state,
                field_name="o estado operacional",
                max_length=80,
            ),
            revision_id=_normalize_optional_reference(
                command.revision_id,
                field_name="o identificador da revisão",
                max_length=160,
            ),
            course_id=_normalize_optional_reference(
                command.course_id,
                field_name="o identificador do curso",
                max_length=120,
            ),
            created_at=datetime.now(UTC),
        )
        return self._repository.save_notification_event(event)

    def notify_account_created(self, account: UserAccount) -> NotificationEvent:
        return self.create_internal_event(
            CreateNotificationEventCommand(
                recipient_user_id=account.user_id,
                event_type=NotificationEventType.ACCOUNT_CREATED,
                title="Cadastro confirmado",
                message=(
                    "Seu cadastro no SGI foi criado. Acompanhe suas atividades "
                    "complementares pelo sistema."
                ),
                related_entity_type="user_account",
                related_entity_id=account.user_id,
            )
        )

    def notify_certificate_submitted(
        self,
        certificate: SubmittedCertificate,
    ) -> NotificationEvent:
        return self.create_internal_event(
            CreateNotificationEventCommand(
                recipient_user_id=certificate.user_id,
                event_type=(
                    NotificationEventType.REENVIO_RECEBIDO
                    if certificate.revision_number > 1
                    else NotificationEventType.SUBMISSAO_RECEBIDA
                ),
                title=(
                    "Reenvio recebido"
                    if certificate.revision_number > 1
                    else "Submissão recebida"
                ),
                message=(
                    ("Reenvio" if certificate.revision_number > 1 else "Envio")
                    + " recebido pelo SGI. O certificado ficará disponível "
                    "para análise docente, sem confirmação automática no IdUFF."
                ),
                related_entity_type="submitted_certificate",
                related_entity_id=certificate.certificate_id,
                event_reason=(
                    "REENVIO" if certificate.revision_number > 1 else "NOVA_SUBMISSAO"
                ),
                academic_state=certificate.docente_status.value,
                revision_id=certificate.revision_id,
                course_id=certificate.course_id,
                notification_id=_official_notification_id(
                    certificate.user_id,
                    (
                        NotificationEventType.REENVIO_RECEBIDO
                        if certificate.revision_number > 1
                        else NotificationEventType.SUBMISSAO_RECEBIDA
                    ),
                    certificate.revision_id or certificate.certificate_id,
                ),
            )
        )

    def notify_docente_status_changed(
        self,
        certificate: ValidatorCertificateDetail,
    ) -> NotificationEvent:
        return self.create_internal_event(
            CreateNotificationEventCommand(
                recipient_user_id=certificate.user_id,
                event_type=_student_decision_event_type(certificate),
                title="Situação da análise docente atualizada",
                message=(
                    f"O certificado {certificate.certificate_id} recebeu a decisão "
                    f"docente {certificate.docente_status.value}. Consulte o detalhe "
                    "e o histórico para ver a justificativa."
                ),
                related_entity_type="submitted_certificate",
                related_entity_id=certificate.certificate_id,
                event_reason=normalize_notification_excerpt(
                    certificate.decision_justification
                ),
                academic_state=certificate.docente_status.value,
                revision_id=certificate.revision_id,
                course_id=certificate.course_id,
                notification_id=_official_notification_id(
                    certificate.user_id,
                    _student_decision_event_type(certificate),
                    certificate.revision_id or certificate.certificate_id,
                ),
            )
        )

    def notify_certificate_available_for_docente(
        self,
        recipient_user_id: str,
        certificate: SubmittedCertificate,
    ) -> NotificationEvent:
        return self.create_internal_event(
            CreateNotificationEventCommand(
                recipient_user_id=recipient_user_id,
                event_type=NotificationEventType.PENDENCIA_VALIDACAO_CRIADA,
                title="Pendência de validação",
                message=(
                    f"O certificado {certificate.certificate_id} foi submetido e "
                    "está disponível na fila docente do curso vinculado."
                ),
                related_entity_type="submitted_certificate",
                related_entity_id=certificate.certificate_id,
                event_reason=(
                    "REENVIO" if certificate.revision_number > 1 else "NOVA_SUBMISSAO"
                ),
                academic_state=certificate.docente_status.value,
                revision_id=certificate.revision_id,
                course_id=certificate.course_id,
                notification_id=_official_notification_id(
                    recipient_user_id,
                    NotificationEventType.PENDENCIA_VALIDACAO_CRIADA,
                    certificate.revision_id or certificate.certificate_id,
                ),
            )
        )

    def notify_institutional_status_changed(
        self,
        certificate: ValidatorCertificateDetail,
    ) -> NotificationEvent:
        if certificate.institutional_status.value != "CONFIRMADO_ACADEMICAMENTE":
            raise InvalidNotificationEventError(
                "Somente a confirmação acadêmica possui notificação oficial nesta missão."
            )
        return self.create_internal_event(
            CreateNotificationEventCommand(
                recipient_user_id=certificate.user_id,
                event_type=NotificationEventType.CONFIRMACAO_ACADEMICA_REGISTRADA,
                title="Situação institucional atualizada",
                message=(
                    f"O certificado {certificate.certificate_id} passou para "
                    f"{certificate.institutional_status.value}. A confirmação "
                    "institucional permanece separada da decisão docente."
                ),
                related_entity_type="submitted_certificate",
                related_entity_id=certificate.certificate_id,
                academic_state=certificate.institutional_status.value,
                revision_id=certificate.revision_id,
                course_id=certificate.course_id,
                notification_id=_official_notification_id(
                    certificate.user_id,
                    NotificationEventType.CONFIRMACAO_ACADEMICA_REGISTRADA,
                    certificate.revision_id or certificate.certificate_id,
                ),
            )
        )

    def list_for_recipient(
        self,
        recipient_user_id: str,
        *,
        course_ids: tuple[str, ...] | None = None,
        event_types: frozenset[NotificationEventType] | None = None,
    ) -> list[NotificationEvent]:
        if not recipient_user_id.strip():
            raise InvalidNotificationEventError("Informe o destinatário da notificação.")
        return self._repository.list_notification_events_by_recipient(
            recipient_user_id,
            course_ids=course_ids,
            event_types=event_types,
        )


def _normalize_optional_reference(
    value: str | None,
    *,
    field_name: str,
    max_length: int,
) -> str | None:
    if value is None:
        return None
    return normalize_notification_text(
        value,
        field_name=field_name,
        max_length=max_length,
    )


def _student_decision_event_type(
    certificate: ValidatorCertificateDetail,
) -> NotificationEventType:
    if certificate.docente_status.value == "DEVOLVIDO_PARA_CORRECAO":
        return NotificationEventType.CORRECAO_SOLICITADA
    if certificate.docente_status.value in {"VALIDADO", "VALIDADO_PARCIAL"}:
        return NotificationEventType.APROVACAO_DOCENTE_REGISTRADA
    if certificate.docente_status.value == "RECUSADO":
        return NotificationEventType.REPROVACAO_DOCENTE_REGISTRADA
    raise InvalidNotificationEventError(
        "O estado docente não possui evento oficial de notificação nesta missão."
    )


def _official_notification_id(
    recipient_user_id: str,
    event_type: NotificationEventType,
    occurrence_id: str,
) -> str:
    return str(
        uuid5(
            NAMESPACE_URL,
            f"sgi:internal-notification:{recipient_user_id}:{event_type.value}:{occurrence_id}",
        )
    )
