"use client";

import type { FormEvent } from "react";
import { useEffect, useState } from "react";
import { DuplicateDecisionPanel } from "./DuplicateDecisionPanel";
import { withSgiBasePath } from "../_components/sgiPath";

type FinalCategoryOption = {
  category_id: string;
  name: string;
  nature: "AC";
  requires_subtype: boolean;
  subtypes: string[];
  subtype_options: Array<{ subtype_id: string; name: string }>;
  rule_text: string;
};

type EvidenceFile = { file_id: string; position: number; original_filename: string; extension: string; size_bytes: number; mime_type: string; uploaded_at: string };

type ValidatorCertificateDetail = {
  certificate_id: string;
  student_name: string;
  student_enrollment: string;
  course_name: string;
  course_code: string;
  grade_name: string;
  category_nature: "AC";
  subtype: string | null;
  proposed_category_id: string;
  proposed_subtype: string | null;
  final_category_id: string | null;
  final_subtype: string | null;
  unit_count: number | null;
  potential_hours: number | null;
  potential_rule: string;
  maximum_allowed_hours: number | null;
  final_category_options: FinalCategoryOption[];
  activity_title: string;
  declared_hours: number;
  realization_month: number;
  realization_year: number;
  reference_semester: string;
  responsible_institution: string;
  proof_type: string;
  original_filename: string;
  file_extension: string;
  file_size_bytes: number;
  file_mime_type: string;
  file_uploaded_at: string;
  file_available: boolean;
  docente_status: string;
  institutional_status: string;
  homologated_hours: number;
  decision_justification: string | null;
  decision_author_name: string | null;
  decided_at: string | null;
  decision_history: ValidatorCertificateDecisionHistoryEntry[];
  institutional_forwarding: ValidatorCertificateInstitutionalForwarding | null;
  submitted_at: string;
  revision_id: string | null;
  revision_number: number;
  project_condition: "COM_PROJETO" | "SEM_PROJETO" | "DESCONHECIDO" | null;
  project_name: string | null;
  scholarship_condition: "COM_BOLSA" | "SEM_BOLSA" | "DESCONHECIDO" | null;
  files: EvidenceFile[];
};

type CertificateRevision = {
  revision_id: string;
  revision_number: number;
  submitted_at: string;
  original_filename: string;
  is_current: boolean;
  files: EvidenceFile[];
};

type TimelineEntry = {
  event_id: string;
  revision_id: string;
  axis: "DOCENTE" | "INSTITUCIONAL";
  new_state: string;
  author_name: string | null;
  reason: string | null;
  occurred_at: string;
};

type InternalNotification = {
  notification_id: string;
  title: string;
  message: string;
  event_reason: string | null;
  created_at: string;
};

type ValidatorCertificateDecisionHistoryEntry = {
  status_type: string;
  previous_value: string | null;
  new_value: string;
  responsible_name: string | null;
  reason: string;
  changed_at: string;
  homologated_hours: number | null;
  final_category_id: string | null;
  final_subtype: string | null;
  revision_id: string | null;
};

type ValidatorCertificateInstitutionalForwarding = {
  protocol_reference: string | null;
  forwarded_at: string;
  registered_at: string;
  responsible_name: string | null;
};

type ValidatorInstitutionalContext = {
  certificate_id: string;
  institutional_status: string;
  institutional_forwarding: ValidatorCertificateInstitutionalForwarding | null;
  can_register_forwarding: boolean;
};

type Feedback = {
  kind: "error" | "success";
  message: string;
} | null;

type ValidatorCertificateAnalysisProps = {
  certificateId: string;
  returnTo?: string;
};

const UNEXPECTED_CERTIFICATE_DETAIL_RESPONSE_MESSAGE =
  "Resposta inesperada ao carregar o certificado para análise.";
const UNEXPECTED_CERTIFICATE_DECISION_RESPONSE_MESSAGE =
  "Resposta inesperada ao registrar a decisão docente.";
const UNEXPECTED_INSTITUTIONAL_FORWARDING_RESPONSE_MESSAGE =
  "Resposta inesperada ao registrar o encaminhamento institucional.";
const UNEXPECTED_INSTITUTIONAL_STATUS_RESPONSE_MESSAGE =
  "Resposta inesperada ao atualizar o status institucional.";

type DocenteDecision =
  | "VALIDADO"
  | "VALIDADO_PARCIAL"
  | "RECUSADO"
  | "DEVOLVIDO_PARA_CORRECAO"
  | "REDUNDANTE"
  | "ARQUIVADO";

const DOCENTE_DECISION_OPTIONS: Array<{
  value: DocenteDecision;
  label: string;
}> = [
  { value: "VALIDADO", label: "Validado" },
  { value: "VALIDADO_PARCIAL", label: "Validado parcialmente" },
  { value: "RECUSADO", label: "Recusado" },
  { value: "DEVOLVIDO_PARA_CORRECAO", label: "Devolvido para correção" },
  { value: "REDUNDANTE", label: "Redundante" },
  { value: "ARQUIVADO", label: "Arquivado" },
];

type InstitutionalFollowUpStatus =
  | "AGUARDANDO_CONFIRMACAO_IDUFF"
  | "CONFIRMADO_ACADEMICAMENTE";

const INSTITUTIONAL_FOLLOW_UP_OPTIONS: Array<{
  value: InstitutionalFollowUpStatus;
  label: string;
}> = [
  {
    value: "AGUARDANDO_CONFIRMACAO_IDUFF",
    label: "Aguardando confirmação do IdUFF",
  },
  {
    value: "CONFIRMADO_ACADEMICAMENTE",
    label: "Confirmado academicamente",
  },
];

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isValidatorCertificateDecisionHistoryEntry(
  value: unknown,
): value is ValidatorCertificateDecisionHistoryEntry {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<ValidatorCertificateDecisionHistoryEntry>;

  return (
    isNonEmptyString(candidate.status_type) &&
    (typeof candidate.previous_value === "string" ||
      candidate.previous_value === null) &&
    isNonEmptyString(candidate.new_value) &&
    (typeof candidate.responsible_name === "string" ||
      candidate.responsible_name === null) &&
    isNonEmptyString(candidate.reason) &&
    isNonEmptyString(candidate.changed_at) &&
    (isFiniteNumber(candidate.homologated_hours) ||
      candidate.homologated_hours === null)
  );
}

function isValidatorCertificateInstitutionalForwarding(
  value: unknown,
): value is ValidatorCertificateInstitutionalForwarding {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<ValidatorCertificateInstitutionalForwarding>;

  return (
    (typeof candidate.protocol_reference === "string" ||
      candidate.protocol_reference === null) &&
    isNonEmptyString(candidate.forwarded_at) &&
    isNonEmptyString(candidate.registered_at) &&
    (typeof candidate.responsible_name === "string" ||
      candidate.responsible_name === null)
  );
}

function isValidatorCertificateDetail(
  value: unknown,
): value is ValidatorCertificateDetail {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<ValidatorCertificateDetail>;

  return (
    isNonEmptyString(candidate.certificate_id) &&
    isNonEmptyString(candidate.student_name) &&
    isNonEmptyString(candidate.student_enrollment) &&
    isNonEmptyString(candidate.course_name) &&
    isNonEmptyString(candidate.course_code) &&
    isNonEmptyString(candidate.grade_name) &&
    candidate.category_nature === "AC" &&
    (typeof candidate.subtype === "string" || candidate.subtype === null) &&
    isNonEmptyString(candidate.activity_title) &&
    isFiniteNumber(candidate.declared_hours) &&
    isFiniteNumber(candidate.realization_month) &&
    isFiniteNumber(candidate.realization_year) &&
    isNonEmptyString(candidate.reference_semester) &&
    isNonEmptyString(candidate.responsible_institution) &&
    isNonEmptyString(candidate.proof_type) &&
    isNonEmptyString(candidate.original_filename) &&
    isNonEmptyString(candidate.file_extension) &&
    isFiniteNumber(candidate.file_size_bytes) &&
    isNonEmptyString(candidate.file_mime_type) &&
    isNonEmptyString(candidate.file_uploaded_at) &&
    typeof candidate.file_available === "boolean" &&
    isNonEmptyString(candidate.docente_status) &&
    isNonEmptyString(candidate.institutional_status) &&
    isFiniteNumber(candidate.homologated_hours) &&
    (typeof candidate.decision_justification === "string" ||
      candidate.decision_justification === null) &&
    (typeof candidate.decision_author_name === "string" ||
      candidate.decision_author_name === null) &&
    (typeof candidate.decided_at === "string" ||
      candidate.decided_at === null) &&
    Array.isArray(candidate.decision_history) &&
    candidate.decision_history.every(
      isValidatorCertificateDecisionHistoryEntry,
    ) &&
    (isValidatorCertificateInstitutionalForwarding(
      candidate.institutional_forwarding,
    ) ||
      candidate.institutional_forwarding === null) &&
    isNonEmptyString(candidate.submitted_at)
    && isFiniteNumber(candidate.revision_number)
  );
}

function isValidatorInstitutionalContext(
  value: unknown,
): value is ValidatorInstitutionalContext {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Partial<ValidatorInstitutionalContext>;
  return (
    isNonEmptyString(candidate.certificate_id) &&
    isNonEmptyString(candidate.institutional_status) &&
    typeof candidate.can_register_forwarding === "boolean" &&
    (candidate.institutional_forwarding === null ||
      isValidatorCertificateInstitutionalForwarding(
        candidate.institutional_forwarding,
      ))
  );
}

function normalizeCertificateDetail(
  payload: ValidatorCertificateDetail,
): ValidatorCertificateDetail {
  const proposedCategoryId = payload.proposed_category_id || "AC_ANTIGA_01";
  return {
    ...payload,
    proposed_category_id: proposedCategoryId,
    proposed_subtype: payload.proposed_subtype ?? payload.subtype ?? null,
    final_category_id: payload.final_category_id ?? null,
    final_subtype: payload.final_subtype ?? null,
    unit_count: payload.unit_count ?? null,
    potential_hours: payload.potential_hours ?? null,
    potential_rule:
      payload.potential_rule || "Carga limitada pela regra da categoria final.",
    maximum_allowed_hours: payload.maximum_allowed_hours ?? null,
    final_category_options:
      payload.final_category_options?.length
        ? payload.final_category_options
        : [
            {
              category_id: proposedCategoryId,
              name: "Categoria proposta pelo aluno",
              nature: "AC",
              requires_subtype: false,
              subtypes: [],
              subtype_options: [],
              rule_text: "Carga limitada pela regra da categoria final.",
            },
          ],
  };
}

function buildCertificateDetailUrl(certificateId: string): string {
  return `/sgi/api/academic/validator-certificates/${encodeURIComponent(certificateId)}`;
}

function buildCertificateDecisionUrl(certificateId: string): string {
  return `/sgi/api/academic/validator-certificates/${encodeURIComponent(
    certificateId,
  )}/decision`;
}

function buildInstitutionalForwardingUrl(certificateId: string): string {
  return `/sgi/api/academic/validator-certificates/${encodeURIComponent(
    certificateId,
  )}/institutional-forwarding`;
}

function buildInstitutionalStatusUrl(certificateId: string): string {
  return buildInstitutionalForwardingUrl(certificateId);
}

function buildCertificateFileUrl(certificateId: string): string {
  return `/sgi/api/academic/validator-certificates/${encodeURIComponent(
    certificateId,
  )}/file`;
}

function readErrorMessage(payload: unknown, fallback: string): string {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "detail" in payload &&
    typeof payload.detail === "string"
  ) {
    return payload.detail;
  }
  return fallback;
}

function isDocenteDecision(value: string): value is DocenteDecision {
  return DOCENTE_DECISION_OPTIONS.some((option) => option.value === value);
}

function isInstitutionalFollowUpStatus(
  value: string,
): value is InstitutionalFollowUpStatus {
  return INSTITUTIONAL_FOLLOW_UP_OPTIONS.some(
    (option) => option.value === value,
  );
}

function categoryAndSubtypeLabel(certificate: ValidatorCertificateDetail): string {
  const category = `Atividades Complementares · ${certificate.final_category_id ?? certificate.proposed_category_id}`;
  return certificate.subtype ? `${category} · ${certificate.subtype}` : category;
}

function realizationPeriodLabel(month: number, year: number): string {
  return `${String(month).padStart(2, "0")}/${year}`;
}

function dateTimeLabel(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("pt-BR", {
    dateStyle: "short",
    timeStyle: "short",
  }).format(date);
}

function dateLabel(value: string): string {
  const [year, month, day] = value.split("-");
  if (year && month && day) {
    return `${day}/${month}/${year}`;
  }
  return value;
}

function fileSizeLabel(sizeBytes: number): string {
  if (sizeBytes < 1024) {
    return `${sizeBytes} bytes`;
  }
  return `${(sizeBytes / 1024).toFixed(1)} KB`;
}

function docenteStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    SUBMETIDO: "Enviado para análise docente",
    EM_ANALISE: "Em análise",
    DEVOLVIDO_PARA_CORRECAO: "Devolvido para correção",
    VALIDADO: "Validado",
    VALIDADO_PARCIAL: "Validado parcialmente",
    RECUSADO: "Recusado",
    DUPLICADO: "Duplicado",
    REDUNDANTE: "Redundante",
    ARQUIVADO: "Arquivado",
  };
  return labels[status] ?? status;
}

function institutionalStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    SEM_ENCAMINHAMENTO_INSTITUCIONAL: "Sem encaminhamento institucional",
    ENCAMINHADO_PARA_TRAMITACAO: "Encaminhado para tramitação",
    AGUARDANDO_CONFIRMACAO_IDUFF: "Aguardando confirmação do IdUFF",
    CONFIRMADO_ACADEMICAMENTE: "Confirmado academicamente",
  };
  return labels[status] ?? status;
}

function decisionHistoryChangeLabel(
  entry: ValidatorCertificateDecisionHistoryEntry,
): string {
  const previous = entry.previous_value
    ? docenteStatusLabel(entry.previous_value)
    : "Sem estado anterior";
  return `${previous} para ${docenteStatusLabel(entry.new_value)}`;
}

function historyHomologatedHoursLabel(hours: number | null): string {
  return hours === null ? "Sem carga homologada" : `${hours}h`;
}

function canRegisterInstitutionalForwarding(
  certificate: ValidatorCertificateDetail,
): boolean {
  return (
    certificate.institutional_forwarding === null &&
    certificate.institutional_status === "SEM_ENCAMINHAMENTO_INSTITUCIONAL" &&
    (certificate.docente_status === "VALIDADO" ||
      certificate.docente_status === "VALIDADO_PARCIAL") &&
    certificate.homologated_hours > 0
  );
}

function nextInstitutionalStatusOptions(
  status: string,
): typeof INSTITUTIONAL_FOLLOW_UP_OPTIONS {
  if (status === "ENCAMINHADO_PARA_TRAMITACAO") {
    return INSTITUTIONAL_FOLLOW_UP_OPTIONS;
  }
  if (status === "AGUARDANDO_CONFIRMACAO_IDUFF") {
    return INSTITUTIONAL_FOLLOW_UP_OPTIONS.filter(
      (option) => option.value === "CONFIRMADO_ACADEMICAMENTE",
    );
  }
  return [];
}

function canUpdateInstitutionalStatus(
  certificate: ValidatorCertificateDetail,
): boolean {
  return (
    certificate.institutional_forwarding !== null &&
    nextInstitutionalStatusOptions(certificate.institutional_status).length > 0
  );
}

export function ValidatorCertificateAnalysis({
  certificateId,
  returnTo = withSgiBasePath("/validador"),
}: ValidatorCertificateAnalysisProps) {
  const normalizedReturnTo = withSgiBasePath(returnTo);
  const [certificate, setCertificate] = useState<ValidatorCertificateDetail | null>(
    null,
  );
  const [institutionalContext, setInstitutionalContext] =
    useState<ValidatorInstitutionalContext | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isForwardingSubmitting, setIsForwardingSubmitting] = useState(false);
  const [isInstitutionalStatusSubmitting, setIsInstitutionalStatusSubmitting] =
    useState(false);
  const [loadFeedback, setLoadFeedback] = useState<Feedback>(null);
  const [decisionFeedback, setDecisionFeedback] = useState<Feedback>(null);
  const [forwardingFeedback, setForwardingFeedback] = useState<Feedback>(null);
  const [institutionalStatusFeedback, setInstitutionalStatusFeedback] =
    useState<Feedback>(null);
  const [selectedDecision, setSelectedDecision] = useState("");
  const [homologatedHours, setHomologatedHours] = useState("");
  const [justification, setJustification] = useState("");
  const [finalCategoryId, setFinalCategoryId] = useState("");
  const [finalSubtype, setFinalSubtype] = useState("");
  const [protocolReference, setProtocolReference] = useState("");
  const [forwardedAt, setForwardedAt] = useState("");
  const [selectedInstitutionalStatus, setSelectedInstitutionalStatus] =
    useState("");
  const [revisions, setRevisions] = useState<CertificateRevision[]>([]);
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [notifications, setNotifications] = useState<InternalNotification[]>([]);

  function syncDecisionForm(payload: ValidatorCertificateDetail) {
    setSelectedDecision(
      isDocenteDecision(payload.docente_status) ? payload.docente_status : "",
    );
    setHomologatedHours(
      payload.docente_status === "VALIDADO_PARCIAL" &&
        payload.homologated_hours > 0
        ? String(payload.homologated_hours)
        : "",
    );
    setJustification(payload.decision_justification ?? "");
    setFinalCategoryId(payload.final_category_id ?? payload.proposed_category_id);
    setFinalSubtype(payload.final_subtype ?? payload.proposed_subtype ?? "");
  }

  function syncInstitutionalForwardingForm(
    payload: ValidatorCertificateDetail | ValidatorInstitutionalContext,
  ) {
    setProtocolReference(payload.institutional_forwarding?.protocol_reference ?? "");
    setForwardedAt(payload.institutional_forwarding?.forwarded_at ?? "");
    setSelectedInstitutionalStatus(
      nextInstitutionalStatusOptions(payload.institutional_status)[0]?.value ?? "",
    );
  }

  useEffect(() => {
    let isMounted = true;

    async function loadCertificate() {
      setIsLoading(true);
      setLoadFeedback(null);
      setDecisionFeedback(null);
      setForwardingFeedback(null);
      setInstitutionalStatusFeedback(null);
      setInstitutionalContext(null);
      try {
        const response = await fetch(buildCertificateDetailUrl(certificateId), {
          cache: "no-store",
        });
        const payload: unknown = await response.json().catch(() => null);
        if (!response.ok) {
          const detailError = readErrorMessage(
            payload,
            "Não foi possível carregar o certificado para análise.",
          );
          try {
            const encoded = encodeURIComponent(certificateId);
            const institutionalResponse = await fetch(
              `/sgi/api/academic/validator-certificates/${encoded}/institutional`,
              { cache: "no-store" },
            );
            const institutionalPayload: unknown = await institutionalResponse
              .json()
              .catch(() => null);
            if (
              institutionalResponse.ok &&
              isValidatorInstitutionalContext(institutionalPayload)
            ) {
              if (isMounted) {
                setInstitutionalContext(institutionalPayload);
                syncInstitutionalForwardingForm(institutionalPayload);
                const timelineResponse = await fetch(
                  `/sgi/api/academic/validator-certificates/${encoded}/timeline`,
                  { cache: "no-store" },
                );
                if (isMounted && timelineResponse.ok) {
                  setTimeline((await timelineResponse.json()) as TimelineEntry[]);
                }
              }
              return;
            }
          } catch {
            // The original denial remains authoritative and non-enumerable.
          }
          throw new Error(detailError);
        }
        if (!isValidatorCertificateDetail(payload)) {
          throw new Error(UNEXPECTED_CERTIFICATE_DETAIL_RESPONSE_MESSAGE);
        }
        if (isMounted) {
          const normalized = normalizeCertificateDetail(payload);
          setCertificate(normalized);
          syncDecisionForm(normalized);
          syncInstitutionalForwardingForm(normalized);
          try {
            const encoded = encodeURIComponent(certificateId);
            const [revisionsResponse, timelineResponse, notificationsResponse] = await Promise.all([
              fetch(`/sgi/api/academic/validator-certificates/${encoded}/revisions`, { cache: "no-store" }),
              fetch(`/sgi/api/academic/validator-certificates/${encoded}/timeline`, { cache: "no-store" }),
              fetch("/sgi/api/academic/notifications", { cache: "no-store" }),
            ]);
            if (!isMounted) return;
            setRevisions(revisionsResponse.ok ? ((await revisionsResponse.json()) as CertificateRevision[]) : []);
            setTimeline(timelineResponse.ok ? ((await timelineResponse.json()) as TimelineEntry[]) : []);
            setNotifications(notificationsResponse.ok ? ((await notificationsResponse.json()) as InternalNotification[]) : []);
          } catch {
            if (isMounted) {
              setRevisions([]);
              setTimeline([]);
              setNotifications([]);
            }
          }
        }
      } catch (error) {
        if (isMounted) {
          setLoadFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível carregar o certificado para análise.",
          });
          setCertificate(null);
        }
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadCertificate();

    return () => {
      isMounted = false;
    };
  }, [certificateId]);

  async function handleDecisionSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!certificate) {
      return;
    }
    setDecisionFeedback(null);

    if (!isDocenteDecision(selectedDecision)) {
      setDecisionFeedback({
        kind: "error",
        message: "Selecione uma decisão docente válida.",
      });
      return;
    }
    const selectedFinalCategory = certificate.final_category_options.find(
      (option) => option.category_id === finalCategoryId,
    );
    if (!selectedFinalCategory) {
      setDecisionFeedback({ kind: "error", message: "Selecione a categoria final." });
      return;
    }
    if (selectedFinalCategory.requires_subtype && !finalSubtype) {
      setDecisionFeedback({ kind: "error", message: "Selecione a modalidade final." });
      return;
    }

    const payload: {
      decision: DocenteDecision;
      homologated_hours?: number;
      justification: string;
      final_category_id: string;
      final_subtype: string | null;
    } = {
      decision: selectedDecision,
      justification: "",
      final_category_id: finalCategoryId,
      final_subtype: finalSubtype || null,
    };

    const normalizedJustification = justification.trim().replace(/\s+/g, " ");
    if (!normalizedJustification) {
      setDecisionFeedback({
        kind: "error",
        message: "Informe a justificativa da decisão docente.",
      });
      return;
    }
    if (normalizedJustification.length > 2000) {
      setDecisionFeedback({
        kind: "error",
        message:
          "A justificativa da decisão docente deve ter no máximo 2000 caracteres.",
      });
      return;
    }
    payload.justification = normalizedJustification;

    if (selectedDecision === "VALIDADO_PARCIAL") {
      const parsedHours = Number(homologatedHours);
      if (!Number.isInteger(parsedHours) || parsedHours < 1) {
        setDecisionFeedback({
          kind: "error",
          message: "Informe a carga horária homologada maior que zero.",
        });
        return;
      }
      const maximum = certificate.maximum_allowed_hours ?? certificate.declared_hours;
      if (parsedHours > maximum) {
        setDecisionFeedback({
          kind: "error",
          message:
            "A carga horária homologada não pode exceder a carga declarada.",
        });
        return;
      }
      payload.homologated_hours = parsedHours;
    }

    setIsSubmitting(true);
    try {
      let response: Response;
      try {
        response = await fetch(
          buildCertificateDecisionUrl(certificate.certificate_id),
          {
            method: "POST",
            headers: {
              "content-type": "application/json",
            },
            body: JSON.stringify(payload),
          },
        );
      } catch {
        throw new Error(
          "Não foi possível conectar ao serviço para registrar a decisão docente. Tente novamente em instantes.",
        );
      }
      const responsePayload: unknown = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(
          readErrorMessage(
            responsePayload,
            "Não foi possível registrar a decisão docente.",
          ),
        );
      }
      if (!isValidatorCertificateDetail(responsePayload)) {
        throw new Error(UNEXPECTED_CERTIFICATE_DECISION_RESPONSE_MESSAGE);
      }
      const normalized = normalizeCertificateDetail(responsePayload);
      setCertificate(normalized);
      syncDecisionForm(normalized);
      syncInstitutionalForwardingForm(normalized);
      setDecisionFeedback({
        kind: "success",
        message:
          "Decisão docente registrada. O eixo institucional permanece sem alteração.",
      });
    } catch (error) {
      setDecisionFeedback({
        kind: "error",
        message:
          error instanceof Error
            ? error.message
            : "Não foi possível registrar a decisão docente.",
      });
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleInstitutionalForwardingSubmit(
    event: FormEvent<HTMLFormElement>,
  ) {
    event.preventDefault();
    const institutionalTarget = certificate ?? institutionalContext;
    if (!institutionalTarget) {
      return;
    }
    setForwardingFeedback(null);

    if (
      certificate
        ? !canRegisterInstitutionalForwarding(certificate)
        : !institutionalContext?.can_register_forwarding
    ) {
      setForwardingFeedback({
        kind: "error",
        message:
          "Apenas certificado com decisão docente aproveitável pode ser encaminhado.",
      });
      return;
    }

    const normalizedProtocol = protocolReference.trim().replace(/\s+/g, " ");
    if (normalizedProtocol && normalizedProtocol.length < 3) {
      setForwardingFeedback({
        kind: "error",
        message: "Informe protocolo ou referência com pelo menos 3 caracteres.",
      });
      return;
    }
    if (normalizedProtocol.length > 120) {
      setForwardingFeedback({
        kind: "error",
        message: "Protocolo ou referência deve ter no máximo 120 caracteres.",
      });
      return;
    }

    const normalizedForwardedAt = forwardedAt.trim();
    if (
      normalizedForwardedAt &&
      !/^\d{4}-\d{2}-\d{2}$/.test(normalizedForwardedAt)
    ) {
      setForwardingFeedback({
        kind: "error",
        message: "Informe a data de encaminhamento no formato AAAA-MM-DD.",
      });
      return;
    }

    setIsForwardingSubmitting(true);
    try {
      let response: Response;
      try {
        response = await fetch(
          buildInstitutionalForwardingUrl(institutionalTarget.certificate_id),
          {
            method: "POST",
            headers: {
              "content-type": "application/json",
            },
            body: JSON.stringify({
              protocol_reference: normalizedProtocol || null,
              forwarded_at: normalizedForwardedAt || null,
            }),
          },
        );
      } catch {
        throw new Error(
          "Não foi possível conectar ao serviço para registrar o encaminhamento institucional. Tente novamente em instantes.",
        );
      }
      const responsePayload: unknown = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(
          readErrorMessage(
            responsePayload,
            "Não foi possível registrar o encaminhamento institucional.",
          ),
        );
      }
      if (
        !isValidatorCertificateDetail(responsePayload) &&
        !isValidatorInstitutionalContext(responsePayload)
      ) {
        throw new Error(UNEXPECTED_INSTITUTIONAL_FORWARDING_RESPONSE_MESSAGE);
      }
      if (isValidatorCertificateDetail(responsePayload)) {
        const normalized = normalizeCertificateDetail(responsePayload);
        setCertificate(normalized);
        syncDecisionForm(normalized);
        syncInstitutionalForwardingForm(normalized);
      } else {
        setInstitutionalContext(responsePayload);
        setCertificate((current) =>
          current && current.certificate_id === responsePayload.certificate_id
            ? {
                ...current,
                institutional_status: responsePayload.institutional_status,
                institutional_forwarding:
                  responsePayload.institutional_forwarding,
              }
            : current,
        );
        syncInstitutionalForwardingForm(responsePayload);
      }
      setForwardingFeedback({
        kind: "success",
        message:
          "Encaminhamento institucional registrado manualmente, sem confirmação automática no IdUFF.",
      });
    } catch (error) {
      setForwardingFeedback({
        kind: "error",
        message:
          error instanceof Error
            ? error.message
            : "Não foi possível registrar o encaminhamento institucional.",
      });
    } finally {
      setIsForwardingSubmitting(false);
    }
  }

  async function handleInstitutionalStatusSubmit(
    event: FormEvent<HTMLFormElement>,
  ) {
    event.preventDefault();
    const institutionalTarget = certificate ?? institutionalContext;
    if (!institutionalTarget) {
      return;
    }
    setInstitutionalStatusFeedback(null);

    const allowedStatuses = nextInstitutionalStatusOptions(
      institutionalTarget.institutional_status,
    ).map((option) => option.value);
    if (
      !isInstitutionalFollowUpStatus(selectedInstitutionalStatus) ||
      !allowedStatuses.includes(selectedInstitutionalStatus)
    ) {
      setInstitutionalStatusFeedback({
        kind: "error",
        message: "Selecione um avanço institucional válido para este certificado.",
      });
      return;
    }

    setIsInstitutionalStatusSubmitting(true);
    try {
      let response: Response;
      try {
        response = await fetch(
          buildInstitutionalStatusUrl(institutionalTarget.certificate_id),
          {
            method: "PATCH",
            headers: {
              "content-type": "application/json",
            },
            body: JSON.stringify({
              status: selectedInstitutionalStatus,
            }),
          },
        );
      } catch {
        throw new Error(
          "Não foi possível conectar ao serviço para atualizar o status institucional. Tente novamente em instantes.",
        );
      }
      const responsePayload: unknown = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(
          readErrorMessage(
            responsePayload,
            "Não foi possível atualizar o status institucional.",
          ),
        );
      }
      if (
        !isValidatorCertificateDetail(responsePayload) &&
        !isValidatorInstitutionalContext(responsePayload)
      ) {
        throw new Error(UNEXPECTED_INSTITUTIONAL_STATUS_RESPONSE_MESSAGE);
      }
      if (isValidatorCertificateDetail(responsePayload)) {
        const normalized = normalizeCertificateDetail(responsePayload);
        setCertificate(normalized);
        syncDecisionForm(normalized);
        syncInstitutionalForwardingForm(normalized);
      } else {
        setInstitutionalContext(responsePayload);
        setCertificate((current) =>
          current && current.certificate_id === responsePayload.certificate_id
            ? {
                ...current,
                institutional_status: responsePayload.institutional_status,
                institutional_forwarding:
                  responsePayload.institutional_forwarding,
              }
            : current,
        );
        syncInstitutionalForwardingForm(responsePayload);
      }
      setInstitutionalStatusFeedback({
        kind: "success",
        message:
          "Status institucional atualizado manualmente sem alterar a decisão docente.",
      });
    } catch (error) {
      setInstitutionalStatusFeedback({
        kind: "error",
        message:
          error instanceof Error
            ? error.message
            : "Não foi possível atualizar o status institucional.",
      });
    } finally {
      setIsInstitutionalStatusSubmitting(false);
    }
  }

  return (
    <section
      className="registration-form validator-certificate-analysis"
      aria-labelledby="validator-certificate-analysis-title"
    >
      <div className="certificate-analysis-heading">
        <div>
          <p className="card-label">Análise docente</p>
          <h2 id="validator-certificate-analysis-title">
            Certificado submetido
          </h2>
          <p className="field-hint">
            Registre a decisão docente manual mantendo o eixo institucional separado.
          </p>
        </div>
        <a className="secondary-action" href={normalizedReturnTo}>
          Voltar à fila
        </a>
      </div>

      {isLoading ? (
        <p className="form-feedback success" role="status">
          Carregando certificado para análise...
        </p>
      ) : null}

      {loadFeedback ? (
        <p className="form-feedback error" role="alert">
          {loadFeedback.message}
        </p>
      ) : null}

      {!isLoading && !loadFeedback && !certificate && institutionalContext ? (
        <>
          <article aria-labelledby="institutional-only-title">
            <p className="card-label">Acompanhamento institucional</p>
            <h3 id="institutional-only-title">Componente institucional autorizado</h3>
            <p>
              A revisão e o eixo docente não estão disponíveis para as capacidades
              atuais. Esta visualização expõe somente o acompanhamento institucional.
            </p>
            <dl className="certificate-history-details">
              <div>
                <dt>Certificado</dt>
                <dd>{institutionalContext.certificate_id}</dd>
              </div>
              <div>
                <dt>Estado institucional</dt>
                <dd>{institutionalStatusLabel(institutionalContext.institutional_status)}</dd>
              </div>
            </dl>
          </article>

          <article aria-labelledby="institutional-only-timeline-title">
            <h3 id="institutional-only-timeline-title">Linha do tempo institucional</h3>
            {timeline.length ? (
              <ol>
                {timeline.map((entry) => (
                  <li key={entry.event_id}>
                    <strong>Eixo institucional</strong> — {institutionalStatusLabel(entry.new_state)} · {dateTimeLabel(entry.occurred_at)}
                    {entry.author_name ? ` · ${entry.author_name}` : ""}
                  </li>
                ))}
              </ol>
            ) : (
              <p>Nenhuma transição institucional registrada.</p>
            )}
          </article>

          <article className="certificate-institutional-forwarding">
            <h3>Tramitação manual ao IdUFF</h3>
            {institutionalContext.institutional_forwarding ? (
              <dl className="certificate-history-details">
                <div><dt>Protocolo/referência</dt><dd>{institutionalContext.institutional_forwarding.protocol_reference ?? "Não informado"}</dd></div>
                <div><dt>Data de encaminhamento</dt><dd>{dateLabel(institutionalContext.institutional_forwarding.forwarded_at)}</dd></div>
                <div><dt>Responsável</dt><dd>{institutionalContext.institutional_forwarding.responsible_name ?? "Não registrado"}</dd></div>
              </dl>
            ) : (
              <p>Nenhum encaminhamento institucional registrado.</p>
            )}

            {!institutionalContext.institutional_forwarding ? (
              <form onSubmit={handleInstitutionalForwardingSubmit} noValidate>
                <label className="field-label" htmlFor="institutional-only-protocol">Protocolo ou referência do trâmite</label>
                <input id="institutional-only-protocol" value={protocolReference} maxLength={120} onChange={(event) => setProtocolReference(event.target.value)} disabled={isForwardingSubmitting || !institutionalContext.can_register_forwarding} />
                <label className="field-label" htmlFor="institutional-only-date">Data de encaminhamento</label>
                <input id="institutional-only-date" type="date" value={forwardedAt} onChange={(event) => setForwardedAt(event.target.value)} disabled={isForwardingSubmitting || !institutionalContext.can_register_forwarding} />
                <button type="submit" disabled={isForwardingSubmitting || !institutionalContext.can_register_forwarding}>
                  {isForwardingSubmitting ? "Registrando..." : "Registrar encaminhamento institucional"}
                </button>
              </form>
            ) : null}

            {institutionalContext.institutional_forwarding && nextInstitutionalStatusOptions(institutionalContext.institutional_status).length ? (
              <form onSubmit={handleInstitutionalStatusSubmit} noValidate>
                <label className="field-label" htmlFor="institutional-only-status">Atualização do eixo institucional</label>
                <select id="institutional-only-status" value={selectedInstitutionalStatus} onChange={(event) => setSelectedInstitutionalStatus(event.target.value)} disabled={isInstitutionalStatusSubmitting} required>
                  {nextInstitutionalStatusOptions(institutionalContext.institutional_status).map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
                </select>
                <button type="submit" disabled={isInstitutionalStatusSubmitting}>
                  {isInstitutionalStatusSubmitting ? "Atualizando..." : "Atualizar status institucional"}
                </button>
              </form>
            ) : null}

            {forwardingFeedback ? <p className={`form-feedback ${forwardingFeedback.kind}`} role={forwardingFeedback.kind === "error" ? "alert" : "status"}>{forwardingFeedback.message}</p> : null}
            {institutionalStatusFeedback ? <p className={`form-feedback ${institutionalStatusFeedback.kind}`} role={institutionalStatusFeedback.kind === "error" ? "alert" : "status"}>{institutionalStatusFeedback.message}</p> : null}
          </article>
        </>
      ) : null}

      {!isLoading && !loadFeedback && certificate ? (
        <>
          <article className="certificate-analysis-summary">
            <div>
              <p className="card-label">Atividade</p>
              <h3>{certificate.activity_title}</h3>
              <p>
                {categoryAndSubtypeLabel(certificate)} ·{" "}
                {certificate.declared_hours}h · {certificate.reference_semester}
              </p>
            </div>
            <dl className="certificate-history-details">
              <div>
                <dt>Aluno</dt>
                <dd>{certificate.student_name}</dd>
              </div>
              <div>
                <dt>Matrícula</dt>
                <dd>{certificate.student_enrollment}</dd>
              </div>
              <div>
                <dt>Curso</dt>
                <dd>
                  {certificate.course_code} · {certificate.course_name}
                </dd>
              </div>
              <div>
                <dt>Grade</dt>
                <dd>{certificate.grade_name}</dd>
              </div>
              <div>
                <dt>Categoria proposta</dt>
                <dd>{certificate.proposed_category_id}{certificate.proposed_subtype ? ` · ${certificate.proposed_subtype}` : ""}</dd>
              </div>
              <div>
                <dt>Categoria final</dt>
                <dd>{certificate.final_category_id ?? "Aguardando decisão"}{certificate.final_subtype ? ` · ${certificate.final_subtype}` : ""}</dd>
              </div>
              <div>
                <dt>Teto potencial informado</dt>
                <dd>{certificate.potential_hours === null ? "Definido na análise" : `${certificate.potential_hours}h`} · {certificate.potential_rule}</dd>
              </div>
              <div>
                <dt>Instituição/projeto</dt>
                <dd>{certificate.responsible_institution}</dd>
              </div>
              <div>
                <dt>Projeto</dt>
                <dd>{certificate.project_condition === "COM_PROJETO" ? certificate.project_name : certificate.project_condition === "SEM_PROJETO" ? "Sem projeto" : "Informação histórica desconhecida"}</dd>
              </div>
              <div>
                <dt>Bolsa</dt>
                <dd>{certificate.scholarship_condition === "COM_BOLSA" ? "Com bolsa" : certificate.scholarship_condition === "SEM_BOLSA" ? "Sem bolsa" : "Informação histórica desconhecida"}</dd>
              </div>
              <div>
                <dt>Revisão corrente</dt>
                <dd>Revisão {certificate.revision_number}</dd>
              </div>
              <div>
                <dt>Tipo de comprovante</dt>
                <dd>{certificate.proof_type}</dd>
              </div>
              <div>
                <dt>Realização</dt>
                <dd>
                  {realizationPeriodLabel(
                    certificate.realization_month,
                    certificate.realization_year,
                  )}
                </dd>
              </div>
              <div>
                <dt>Submissão</dt>
                <dd>{dateTimeLabel(certificate.submitted_at)}</dd>
              </div>
              <div>
                <dt>Eixo docente</dt>
                <dd>
                  <span className="certificate-status-label">
                    {docenteStatusLabel(certificate.docente_status)}
                  </span>
                  <span className="certificate-status-hint">
                    Decisão atual registrada no eixo docente.
                  </span>
                </dd>
              </div>
              <div>
                <dt>Carga homologada</dt>
                <dd>{certificate.homologated_hours}h</dd>
              </div>
              <div>
                <dt>Justificativa da decisão</dt>
                <dd>
                  {certificate.decision_justification ??
                    "Ainda não registrada."}
                </dd>
              </div>
              <div>
                <dt>Autor da decisão</dt>
                <dd>
                  {certificate.decision_author_name ??
                    "Ainda não registrado."}
                </dd>
              </div>
              <div>
                <dt>Data da decisão</dt>
                <dd>
                  {certificate.decided_at
                    ? dateTimeLabel(certificate.decided_at)
                    : "Ainda não registrada."}
                </dd>
              </div>
              <div>
                <dt>Eixo institucional</dt>
                <dd>
                  <span className="certificate-status-label">
                    {institutionalStatusLabel(certificate.institutional_status)}
                  </span>
                  <span className="certificate-status-hint">
                    Estado independente da tramitação institucional.
                  </span>
                </dd>
              </div>
            </dl>
          </article>

          <article aria-labelledby="validator-revisions-title">
            <h3 id="validator-revisions-title">Histórico de revisões</h3>
            {revisions.length ? (
              <ol>{revisions.map((revision) => (
                <li key={revision.revision_id}>
                  Revisão {revision.revision_number}{revision.is_current ? " — atual" : ""} · {dateTimeLabel(revision.submitted_at)} ·{" "}
                  <ol>{(revision.files ?? []).map((file) => (
                    <li key={file.file_id}><a
                      href={`/sgi/api/academic/validator-certificates/${encodeURIComponent(certificate.certificate_id)}/revisions/${encodeURIComponent(revision.revision_id)}/files/${encodeURIComponent(file.file_id)}`}
                    >{file.original_filename}</a></li>
                  ))}</ol>
                </li>
              ))}</ol>
            ) : <p>Nenhuma revisão anterior disponível.</p>}
          </article>

          <article aria-labelledby="validator-timeline-title">
            <h3 id="validator-timeline-title">Linha do tempo acadêmica</h3>
            {timeline.length ? (
              <ol>{timeline.map((entry) => (
                <li key={entry.event_id}><strong>Eixo {entry.axis === "DOCENTE" ? "docente" : "institucional"}</strong>: {entry.new_state} · {entry.author_name ?? "Autoria não identificada"} · {dateTimeLabel(entry.occurred_at)}{entry.reason ? ` — ${entry.reason}` : ""}</li>
              ))}</ol>
            ) : <p>Nenhuma transição disponível para as capacidades atuais.</p>}
          </article>

          <article aria-labelledby="validator-notifications-title">
            <h3 id="validator-notifications-title">Notificações pertinentes</h3>
            {notifications.length ? (
              <ul>{notifications.map((notification) => (
                <li key={notification.notification_id}><strong>{notification.title}</strong> — {notification.message} · {dateTimeLabel(notification.created_at)}</li>
              ))}</ul>
            ) : <p>Nenhuma notificação pertinente ao escopo atual.</p>}
          </article>

          <article
            className="certificate-institutional-forwarding"
            aria-labelledby="certificate-institutional-forwarding-title"
          >
            <div>
              <p className="card-label">Encaminhamento institucional</p>
              <h3 id="certificate-institutional-forwarding-title">
                Tramitação manual ao IdUFF
              </h3>
              <p>
                Este registro não confirma carga no IdUFF e não altera a decisão
                docente.
              </p>
            </div>

            {certificate.institutional_forwarding ? (
              <dl className="certificate-history-details">
                <div>
                  <dt>Protocolo/referência</dt>
                  <dd>
                    {certificate.institutional_forwarding.protocol_reference ??
                      "Não informado"}
                  </dd>
                </div>
                <div>
                  <dt>Data de encaminhamento</dt>
                  <dd>
                    {dateLabel(certificate.institutional_forwarding.forwarded_at)}
                  </dd>
                </div>
                <div>
                  <dt>Responsável pelo último registro</dt>
                  <dd>
                    {certificate.institutional_forwarding.responsible_name ??
                      "Não registrado"}
                  </dd>
                </div>
                <div>
                  <dt>Registrado no SGI</dt>
                  <dd>
                    {dateTimeLabel(
                      certificate.institutional_forwarding.registered_at,
                    )}
                  </dd>
                </div>
              </dl>
            ) : (
              <p className="form-feedback success" role="status">
                Nenhum encaminhamento institucional registrado para este certificado.
              </p>
            )}

            {canUpdateInstitutionalStatus(certificate) ? (
              <form
                className="certificate-forwarding-form"
                onSubmit={handleInstitutionalStatusSubmit}
                noValidate
              >
                <div className="form-field">
                  <label
                    className="field-label"
                    htmlFor="institutional-status"
                  >
                    Atualização do eixo institucional
                  </label>
                  <select
                    id="institutional-status"
                    name="institutional_status"
                    value={selectedInstitutionalStatus}
                    onChange={(event) => {
                      setSelectedInstitutionalStatus(event.target.value);
                      setInstitutionalStatusFeedback(null);
                    }}
                    disabled={isInstitutionalStatusSubmitting}
                    required
                  >
                    {nextInstitutionalStatusOptions(
                      certificate.institutional_status,
                    ).map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  <p className="field-hint">
                    Atualização manual. Não há consulta automática ao IdUFF.
                  </p>
                </div>

                <div className="certificate-decision-actions">
                  <button
                    type="submit"
                    disabled={isInstitutionalStatusSubmitting}
                  >
                    {isInstitutionalStatusSubmitting
                      ? "Atualizando..."
                      : "Atualizar status institucional"}
                  </button>
                </div>

                {isInstitutionalStatusSubmitting ? (
                  <p className="form-feedback success" role="status">
                    Atualizando status institucional...
                  </p>
                ) : null}

                {institutionalStatusFeedback ? (
                  <p
                    className={`form-feedback ${institutionalStatusFeedback.kind}`}
                    role={
                      institutionalStatusFeedback.kind === "error"
                        ? "alert"
                        : "status"
                    }
                  >
                    {institutionalStatusFeedback.message}
                  </p>
                ) : null}
              </form>
            ) : null}

            {certificate.institutional_forwarding !== null &&
            certificate.institutional_status === "CONFIRMADO_ACADEMICAMENTE" ? (
              <p className="form-feedback success" role="status">
                Confirmação acadêmica registrada manualmente no eixo institucional.
              </p>
            ) : null}

            {!canUpdateInstitutionalStatus(certificate) &&
            certificate.institutional_forwarding !== null &&
            institutionalStatusFeedback ? (
              <p
                className={`form-feedback ${institutionalStatusFeedback.kind}`}
                role={
                  institutionalStatusFeedback.kind === "error"
                    ? "alert"
                    : "status"
                }
              >
                {institutionalStatusFeedback.message}
              </p>
            ) : null}

            {!canRegisterInstitutionalForwarding(certificate) &&
            certificate.institutional_forwarding === null ? (
              <p className="form-feedback error" role="status">
                O encaminhamento só fica disponível após decisão docente com
                aproveitamento e carga homologada.
              </p>
            ) : null}

            {certificate.institutional_forwarding === null ? (
              <form
                className="certificate-forwarding-form"
                onSubmit={handleInstitutionalForwardingSubmit}
                noValidate
              >
                <div className="form-field">
                  <label className="field-label" htmlFor="protocol-reference">
                    Protocolo ou referência do trâmite
                  </label>
                  <input
                    id="protocol-reference"
                    name="protocol_reference"
                    type="text"
                    maxLength={120}
                    value={protocolReference}
                    onChange={(event) => {
                      setProtocolReference(event.target.value);
                      setForwardingFeedback(null);
                    }}
                    disabled={
                      isForwardingSubmitting ||
                      !canRegisterInstitutionalForwarding(certificate)
                    }
                  />
                  <p className="field-hint">
                    Campo opcional quando ainda não houver protocolo institucional.
                  </p>
                </div>

                <div className="form-field">
                  <label className="field-label" htmlFor="forwarded-at">
                    Data de encaminhamento
                  </label>
                  <input
                    id="forwarded-at"
                    name="forwarded_at"
                    type="date"
                    value={forwardedAt}
                    onChange={(event) => {
                      setForwardedAt(event.target.value);
                      setForwardingFeedback(null);
                    }}
                    disabled={
                      isForwardingSubmitting ||
                      !canRegisterInstitutionalForwarding(certificate)
                    }
                  />
                  <p className="field-hint">
                    Se ficar em branco, o backend registra a data atual da ação.
                  </p>
                </div>

                <div className="certificate-decision-actions">
                  <button
                    type="submit"
                    disabled={
                      isForwardingSubmitting ||
                      !canRegisterInstitutionalForwarding(certificate)
                    }
                  >
                    {isForwardingSubmitting
                      ? "Registrando..."
                      : "Registrar encaminhamento institucional"}
                  </button>
                </div>

                {isForwardingSubmitting ? (
                  <p className="form-feedback success" role="status">
                    Registrando encaminhamento institucional...
                  </p>
                ) : null}

                {forwardingFeedback ? (
                  <p
                    className={`form-feedback ${forwardingFeedback.kind}`}
                    role={
                      forwardingFeedback.kind === "error" ? "alert" : "status"
                    }
                  >
                    {forwardingFeedback.message}
                  </p>
                ) : null}
              </form>
            ) : null}

            {certificate.institutional_forwarding !== null && forwardingFeedback ? (
              <p
                className={`form-feedback ${forwardingFeedback.kind}`}
                role={forwardingFeedback.kind === "error" ? "alert" : "status"}
              >
                {forwardingFeedback.message}
              </p>
            ) : null}
          </article>

          <article
            className="certificate-decision-history"
            aria-labelledby="certificate-decision-history-title"
          >
            <div>
              <p className="card-label">Histórico docente</p>
              <h3 id="certificate-decision-history-title">
                Alterações registradas
              </h3>
            </div>

            {certificate.decision_history.length > 0 ? (
              <ol className="decision-history-list">
                {certificate.decision_history.map((entry, index) => (
                  <li
                    className="decision-history-item"
                    key={`${entry.changed_at}-${entry.new_value}-${index}`}
                  >
                    <dl className="certificate-history-details">
                      <div>
                        <dt>Alteração</dt>
                        <dd>{decisionHistoryChangeLabel(entry)}</dd>
                      </div>
                      <div>
                        <dt>Carga homologada</dt>
                        <dd>
                          {historyHomologatedHoursLabel(
                            entry.homologated_hours,
                          )}
                        </dd>
                      </div>
                      <div>
                        <dt>Responsável</dt>
                        <dd>{entry.responsible_name ?? "Não registrado"}</dd>
                      </div>
                      <div>
                        <dt>Data</dt>
                        <dd>{dateTimeLabel(entry.changed_at)}</dd>
                      </div>
                      {entry.revision_id ? (
                        <div>
                          <dt>Revisão de referência</dt>
                          <dd>{entry.revision_id}</dd>
                        </div>
                      ) : null}
                      <div>
                        <dt>Justificativa</dt>
                        <dd>{entry.reason}</dd>
                      </div>
                    </dl>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="form-feedback success" role="status">
                Nenhuma alteração docente registrada.
              </p>
            )}
          </article>

          <article
            className="certificate-file-card"
            aria-labelledby="certificate-file-title"
          >
            <div>
              <p className="card-label">Comprovantes</p>
              <h3 id="certificate-file-title">Coleção de evidências</h3>
            </div>

            {certificate.file_available ? (
              <ol>{(certificate.files ?? []).map((file) => (
                <li key={file.file_id}>
                  <a className="secondary-action" href={`/sgi/api/academic/validator-certificates/${encodeURIComponent(certificate.certificate_id)}/files/${encodeURIComponent(file.file_id)}`} target="_blank" rel="noreferrer">
                    Abrir {file.original_filename}
                  </a>{" "}({fileSizeLabel(file.size_bytes)} · {dateTimeLabel(file.uploaded_at)})
                </li>
              ))}</ol>
            ) : (
              <p className="form-feedback error" role="status">
                Arquivo comprobatório indisponível para abertura.
              </p>
            )}
          </article>

          <DuplicateDecisionPanel certificateId={certificate.certificate_id} revisionId={certificate.revision_id} />

          <form
            className="certificate-decision-form"
            onSubmit={handleDecisionSubmit}
            noValidate
          >
            <div className="form-field">
              <label className="field-label" htmlFor="final-category">
                Categoria final de AC
              </label>
              <select
                id="final-category"
                value={finalCategoryId}
                onChange={(event) => {
                  setFinalCategoryId(event.target.value);
                  setFinalSubtype("");
                  setDecisionFeedback(null);
                }}
                disabled={isSubmitting}
                required
              >
                <option value="">Selecione a categoria final</option>
                {certificate.final_category_options.map((option) => (
                  <option key={option.category_id} value={option.category_id}>
                    {option.name}
                  </option>
                ))}
              </select>
              <p className="field-hint">
                Proposta do aluno: {certificate.proposed_category_id}. A alteração
                fica registrada com a justificativa e a autoria da decisão.
              </p>
            </div>

            {certificate.final_category_options.find(
              (option) => option.category_id === finalCategoryId,
            )?.subtype_options.length ? (
              <div className="form-field">
                <label className="field-label" htmlFor="final-subtype">
                  Modalidade final
                </label>
                <select
                  id="final-subtype"
                  value={finalSubtype}
                  onChange={(event) => setFinalSubtype(event.target.value)}
                  disabled={isSubmitting}
                  required
                >
                  <option value="">Selecione a modalidade</option>
                  {certificate.final_category_options
                    .find((option) => option.category_id === finalCategoryId)
                    ?.subtype_options.map((subtype) => (
                      <option key={subtype.subtype_id} value={subtype.subtype_id}>
                        {subtype.name}
                      </option>
                    ))}
                </select>
              </div>
            ) : null}

            <div className="form-field">
              <label className="field-label" htmlFor="docente-decision">
                Decisão docente
              </label>
              <select
                id="docente-decision"
                name="decision"
                value={selectedDecision}
                onChange={(event) => {
                  const nextDecision = event.target.value;
                  setSelectedDecision(nextDecision);
                  setDecisionFeedback(null);
                  if (nextDecision !== "VALIDADO_PARCIAL") {
                    setHomologatedHours("");
                  }
                }}
                disabled={isSubmitting}
                required
              >
                <option value="">Selecione a decisão</option>
                {DOCENTE_DECISION_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>

            {selectedDecision === "VALIDADO_PARCIAL" ? (
              <div className="form-field">
                <label className="field-label" htmlFor="homologated-hours">
                  Carga homologada manual
                </label>
                <input
                  id="homologated-hours"
                  name="homologated_hours"
                  type="number"
                  min="1"
                  max={certificate.maximum_allowed_hours ?? certificate.declared_hours}
                  value={homologatedHours}
                  onChange={(event) => {
                    setHomologatedHours(event.target.value);
                    setDecisionFeedback(null);
                  }}
                  disabled={isSubmitting}
                  required
                />
                <p className="field-hint">
                  Máximo permitido pela carga documentada e regra final: {certificate.maximum_allowed_hours ?? certificate.declared_hours}h.
                </p>
              </div>
            ) : null}

            <div className="form-field">
              <label className="field-label" htmlFor="decision-justification">
                Justificativa da decisão docente
              </label>
              <textarea
                id="decision-justification"
                name="justification"
                rows={4}
                maxLength={2000}
                value={justification}
                onChange={(event) => {
                  setJustification(event.target.value);
                  setDecisionFeedback(null);
                }}
                aria-describedby="decision-justification-hint"
                disabled={isSubmitting}
                required
              />
              <p className="field-hint" id="decision-justification-hint">
                Campo obrigatório. Explique a decisão manual de forma objetiva.
              </p>
            </div>

            <div className="certificate-decision-actions">
              <button type="submit" disabled={isSubmitting}>
                {isSubmitting ? "Registrando..." : "Registrar decisão docente"}
              </button>
              <a className="secondary-action" href={normalizedReturnTo}>
                Voltar à fila
              </a>
            </div>

            {isSubmitting ? (
              <p className="form-feedback success" role="status">
                Registrando decisão docente...
              </p>
            ) : null}

            {decisionFeedback ? (
              <p
                className={`form-feedback ${decisionFeedback.kind}`}
                role={decisionFeedback.kind === "error" ? "alert" : "status"}
              >
                {decisionFeedback.message}
              </p>
            ) : null}
          </form>
        </>
      ) : null}
    </section>
  );
}
