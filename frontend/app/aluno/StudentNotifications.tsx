"use client";

import { useEffect, useState } from "react";

type NotificationEventType =
  | "ACCOUNT_CREATED"
  | "CERTIFICATE_SUBMITTED"
  | "DOCENTE_STATUS_CHANGED"
  | "INSTITUTIONAL_STATUS_CHANGED"
  | "CERTIFICATE_REFUSED"
  | "WORKLOAD_ALERT"
  | "SUBMISSAO_RECEBIDA"
  | "REENVIO_RECEBIDO"
  | "CORRECAO_SOLICITADA"
  | "APROVACAO_DOCENTE_REGISTRADA"
  | "REPROVACAO_DOCENTE_REGISTRADA"
  | "CONFIRMACAO_ACADEMICA_REGISTRADA"
  | "PENDENCIA_VALIDACAO_CRIADA"
  | "INTERVENCAO_OPERACIONAL_REQUERIDA";

type StudentNotification = {
  notification_id: string;
  event_type: NotificationEventType;
  title: string;
  message: string;
  related_entity_type: string | null;
  related_entity_id: string | null;
  created_at: string;
  recipient_user_id: string;
  channel: "INTERNAL";
  event_reason: string | null;
  academic_state: string | null;
  operational_state: string | null;
  revision_id: string | null;
  course_id: string | null;
};

type Feedback = {
  kind: "error";
  message: string;
} | null;

const UNEXPECTED_NOTIFICATIONS_RESPONSE_MESSAGE =
  "Resposta inesperada ao carregar notificações internas.";

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isNotificationEventType(value: unknown): value is NotificationEventType {
  return (
    value === "ACCOUNT_CREATED" ||
    value === "CERTIFICATE_SUBMITTED" ||
    value === "DOCENTE_STATUS_CHANGED" ||
    value === "INSTITUTIONAL_STATUS_CHANGED" ||
    value === "CERTIFICATE_REFUSED" ||
    value === "WORKLOAD_ALERT" ||
    value === "SUBMISSAO_RECEBIDA" ||
    value === "REENVIO_RECEBIDO" ||
    value === "CORRECAO_SOLICITADA" ||
    value === "APROVACAO_DOCENTE_REGISTRADA" ||
    value === "REPROVACAO_DOCENTE_REGISTRADA" ||
    value === "CONFIRMACAO_ACADEMICA_REGISTRADA" ||
    value === "PENDENCIA_VALIDACAO_CRIADA" ||
    value === "INTERVENCAO_OPERACIONAL_REQUERIDA"
  );
}

function isStudentNotification(value: unknown): value is StudentNotification {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<StudentNotification>;
  return (
    isNonEmptyString(candidate.notification_id) &&
    isNotificationEventType(candidate.event_type) &&
    isNonEmptyString(candidate.title) &&
    isNonEmptyString(candidate.message) &&
    (typeof candidate.related_entity_type === "string" ||
      candidate.related_entity_type === null) &&
    (typeof candidate.related_entity_id === "string" ||
      candidate.related_entity_id === null) &&
    isNonEmptyString(candidate.created_at)
    && candidate.channel === "INTERNAL"
  );
}

function isStudentNotificationList(
  payload: unknown,
): payload is StudentNotification[] {
  return Array.isArray(payload) && payload.every(isStudentNotification);
}

function readErrorMessage(payload: unknown): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }
  return "Não foi possível carregar suas notificações internas.";
}

function createdAtLabel(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("pt-BR", {
    dateStyle: "short",
    timeStyle: "short",
  }).format(date);
}

function contextLabel(notification: StudentNotification): string {
  if (
    notification.related_entity_type === "submitted_certificate" &&
    notification.related_entity_id
  ) {
    return "Relacionado a certificado submetido no histórico.";
  }

  if (notification.related_entity_type === "student_dashboard") {
    return "Relacionado ao acompanhamento de carga horária no painel.";
  }

  if (notification.related_entity_type === "user_account") {
    return "Relacionado à conta local do SGI.";
  }

  return "Notificação interna do processo no SGI.";
}

export function StudentNotifications() {
  const [notifications, setNotifications] = useState<StudentNotification[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [feedback, setFeedback] = useState<Feedback>(null);

  useEffect(() => {
    let isMounted = true;

    async function loadNotifications() {
      setIsLoading(true);
      setFeedback(null);
      try {
        const response = await fetch("/sgi/api/academic/notifications", {
          cache: "no-store",
        });
        const payload: unknown = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(readErrorMessage(payload));
        }
        if (!isStudentNotificationList(payload)) {
          throw new Error(UNEXPECTED_NOTIFICATIONS_RESPONSE_MESSAGE);
        }
        if (isMounted) {
          setNotifications(payload);
        }
      } catch (error) {
        if (isMounted) {
          setFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível carregar suas notificações internas.",
          });
          setNotifications([]);
        }
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadNotifications();
    window.addEventListener("sgi:certificate-submitted", loadNotifications);

    return () => {
      isMounted = false;
      window.removeEventListener("sgi:certificate-submitted", loadNotifications);
    };
  }, []);

  return (
    <section className="student-notifications" aria-labelledby="notifications-title">
      <div>
        <p className="card-label">Notificações internas</p>
        <h2 id="notifications-title">Acompanhamento do processo</h2>
        <p className="field-hint">
          Mensagens internas do SGI sobre cadastro, envio de certificados e
          movimentações do processo. Não há envio por e-mail, SMS ou push no V0.
        </p>
      </div>

      {isLoading ? (
        <p className="form-feedback success" role="status">
          Carregando notificações internas...
        </p>
      ) : null}

      {feedback ? (
        <p className="form-feedback error" role="alert">
          {feedback.message}
        </p>
      ) : null}

      {!isLoading && !feedback && notifications.length === 0 ? (
        <p className="form-feedback success" role="status">
          Nenhuma notificação interna disponível. Quando houver eventos do
          processo, eles aparecerão aqui.
        </p>
      ) : null}

      {notifications.length > 0 ? (
        <ul className="notification-list">
          {notifications.map((notification) => (
            <li className="notification-item" key={notification.notification_id}>
              <div>
                <h3>{notification.title}</h3>
                <p>{notification.message}</p>
              </div>
              <dl className="notification-details">
                <div>
                  <dt>Data</dt>
                  <dd>{createdAtLabel(notification.created_at)}</dd>
                </div>
                <div>
                  <dt>Contexto</dt>
                  <dd>{contextLabel(notification)}</dd>
                </div>
                <div>
                  <dt>Canal</dt>
                  <dd>Interno</dd>
                </div>
                {notification.event_reason ? (
                  <div><dt>Motivo</dt><dd>{notification.event_reason}</dd></div>
                ) : null}
                {notification.academic_state ? (
                  <div><dt>Estado acadêmico</dt><dd>{notification.academic_state}</dd></div>
                ) : null}
                {notification.operational_state ? (
                  <div><dt>Estado operacional</dt><dd>{notification.operational_state}</dd></div>
                ) : null}
                {notification.revision_id ? (
                  <div><dt>Revisão</dt><dd>{notification.revision_id}</dd></div>
                ) : null}
              </dl>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
