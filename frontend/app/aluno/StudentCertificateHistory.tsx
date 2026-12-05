"use client";

import { useEffect, useMemo, useState } from "react";

type StudentCertificate = {
  certificate_id: string;
  category_nature: "AC";
  subtype: string | null;
  activity_title: string;
  declared_hours: number;
  realization_month: number;
  realization_year: number;
  reference_semester: string;
  responsible_institution: string;
  proof_type: string;
  original_filename: string;
  docente_status: string;
  institutional_status: string;
  submitted_at: string;
  withdrawn_at?: string | null;
  revision_id: string | null;
  revision_number: number;
  project_condition: "COM_PROJETO" | "SEM_PROJETO" | "DESCONHECIDO" | null;
  project_name: string | null;
  scholarship_condition: "COM_BOLSA" | "SEM_BOLSA" | "DESCONHECIDO" | null;
  files: EvidenceFile[];
};

type EvidenceFile = { file_id: string; position: number; original_filename: string; extension: string; size_bytes: number; mime_type: string; uploaded_at: string };

type CertificateRevision = {
  revision_id: string;
  revision_number: number;
  submitted_at: string;
  author_user_id: string;
  activity_title: string;
  declared_hours: number;
  realization_month: number;
  realization_year: number;
  reference_semester: string;
  responsible_institution: string;
  proof_type: string;
  category_nature: "AC";
  subtype: string | null;
  original_filename: string;
  project_condition: "COM_PROJETO" | "SEM_PROJETO" | "DESCONHECIDO";
  project_name: string | null;
  scholarship_condition: "COM_BOLSA" | "SEM_BOLSA" | "DESCONHECIDO";
  is_current: boolean;
  files: EvidenceFile[];
};

type TimelineEntry = {
  event_id: string;
  revision_id: string;
  axis: "DOCENTE" | "INSTITUCIONAL";
  previous_state: string | null;
  new_state: string;
  author_name: string | null;
  reason: string | null;
  occurred_at: string;
};

type Feedback = {
  kind: "error";
  message: string;
} | null;

const UNEXPECTED_CERTIFICATES_RESPONSE_MESSAGE =
  "Resposta inesperada ao carregar certificados submetidos.";

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isStudentCertificate(value: unknown): value is StudentCertificate {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<StudentCertificate>;

  return (
    isNonEmptyString(candidate.certificate_id) &&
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
    isNonEmptyString(candidate.docente_status) &&
    isNonEmptyString(candidate.institutional_status) &&
    isNonEmptyString(candidate.submitted_at)
    && isFiniteNumber(candidate.revision_number)
  );
}

function isHistoryItem(value: unknown): boolean {
  if (typeof value !== "object" || value === null) return false;
  const item = value as Record<string, unknown>;
  const student = item.student as Record<string, unknown> | undefined;
  const course = item.course as Record<string, unknown> | undefined;
  const grade = item.grade as Record<string, unknown> | undefined;
  const category = item.category as Record<string, unknown> | undefined;
  const validStatus = ["SUBMETIDO", "EM_ANALISE", "DEVOLVIDO_PARA_CORRECAO", "VALIDADO", "VALIDADO_PARCIAL", "RECUSADO", "DUPLICADO", "REDUNDANTE", "ARQUIVADO"];
  const validInstitutionalStatus = ["SEM_ENCAMINHAMENTO_INSTITUCIONAL", "ENCAMINHADO_PARA_TRAMITACAO", "AGUARDANDO_CONFIRMACAO_IDUFF", "CONFIRMADO_ACADEMICAMENTE"];
  return (
    isNonEmptyString(item.certificate_id) &&
    isNonEmptyString(item.current_revision_id) &&
    isFiniteNumber(item.revision_number) && Number(item.revision_number) >= 1 &&
    !!student && isNonEmptyString(student.user_id) && isNonEmptyString(student.name) && isNonEmptyString(student.enrollment) &&
    !!course && isNonEmptyString(course.course_id) && isNonEmptyString(course.code) && isNonEmptyString(course.name) &&
    !!grade && isNonEmptyString(grade.grade_id) && isNonEmptyString(grade.name) &&
    !!category && category.nature === "AC" && (typeof category.subtype === "string" || category.subtype === null) && isNonEmptyString(category.category_id) &&
    isNonEmptyString(item.activity_title) && isFiniteNumber(item.declared_hours) && Number(item.declared_hours) >= 0 &&
    typeof item.reference_semester === "string" && /^\d{4}\.[12]$/.test(item.reference_semester) &&
    typeof item.docente_status === "string" && validStatus.includes(item.docente_status) &&
    typeof item.institutional_status === "string" && validInstitutionalStatus.includes(item.institutional_status) &&
    isNonEmptyString(item.submitted_at) && (item.decided_at === null || isNonEmptyString(item.decided_at))
  );
}

function reportHistoryItems(payload: unknown): StudentCertificate[] | null {
  if (typeof payload !== "object" || payload === null || !("items" in payload)) {
    return null;
  }
  const items = (payload as { items?: unknown }).items;
  const page = (payload as { page?: Record<string, unknown> }).page;
  const queryDefinition = (payload as { query_definition?: Record<string, unknown> }).query_definition;
  const metric = (payload as { metric?: Record<string, unknown> }).metric;
  const filters = queryDefinition?.filters as Record<string, unknown> | undefined;
  const expectedFilterKeys = ["q", "reference_semester", "category_id", "docente_status", "institutional_status", "page_size"];
  if (!Array.isArray(items) || !page || typeof page.page_size !== "number" || !Number.isInteger(page.page_size) || page.page_size < 1 || page.page_size > 100 || typeof page.has_more !== "boolean" || (page.next_cursor !== null && (typeof page.next_cursor !== "string" || page.next_cursor.length > 2048)) ||
    !queryDefinition || queryDefinition.report_type !== "STUDENT_CERTIFICATE_HISTORY" || !Array.isArray(queryDefinition.order) || queryDefinition.order.join(",") !== "submitted_at:desc,certificate_id:desc" || !isNonEmptyString(queryDefinition.reference_at) ||
    !filters || Object.keys(filters).length !== expectedFilterKeys.length || !expectedFilterKeys.every((key) => key in filters) || filters.page_size !== page.page_size ||
    !metric || metric.name !== "PAGE_ITEMS" || metric.unit !== "CERTIFICATES" || metric.value !== items.length) return null;
  if (!items.every(isHistoryItem)) return null;
  return items.map((item) => {
    const value = item as Record<string, unknown>;
    const student = (value.student ?? {}) as Record<string, unknown>;
    const category = (value.category ?? {}) as Record<string, unknown>;
    const course = (value.course ?? {}) as Record<string, unknown>;
    return {
      certificate_id: String(value.certificate_id ?? ""),
      category_nature: category.nature as "AC",
      subtype: typeof category.subtype === "string" ? category.subtype : null,
      activity_title: String(value.activity_title ?? ""),
      declared_hours: Number(value.declared_hours ?? 0),
      realization_month: 0,
      realization_year: 0,
      reference_semester: String(value.reference_semester ?? ""),
      responsible_institution: "Detalhe disponível sob demanda",
      proof_type: "Detalhe disponível sob demanda",
      original_filename: "Detalhe disponível sob demanda",
      docente_status: String(value.docente_status ?? ""),
      institutional_status: String(value.institutional_status ?? ""),
      submitted_at: String(value.submitted_at ?? ""),
      revision_id: typeof value.current_revision_id === "string" ? value.current_revision_id : null,
      revision_number: Number(value.revision_number ?? 0),
      project_condition: "DESCONHECIDO",
      project_name: null,
      scholarship_condition: "DESCONHECIDO",
      files: [],
    };
  });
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
  return "Não foi possível carregar seus certificados submetidos.";
}

function categoryAndSubtypeLabel(certificate: StudentCertificate): string {
  const category = "Atividades Complementares";
  return certificate.subtype ? `${category} · ${certificate.subtype}` : category;
}

function realizationPeriodLabel(month: number, year: number): string {
  return `${String(month).padStart(2, "0")}/${year}`;
}

function submittedAtLabel(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("pt-BR", {
    dateStyle: "short",
    timeStyle: "short",
  }).format(date);
}

function docenteStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    SUBMETIDO: "Enviado para análise docente",
    EM_ANALISE: "Em análise docente",
    DEVOLVIDO_PARA_CORRECAO: "Devolvido para correção",
    VALIDADO: "Validado pela professora",
    VALIDADO_PARCIAL: "Validado parcialmente pela professora",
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

function docenteStatusHint(status: string): string {
  if (status === "VALIDADO" || status === "VALIDADO_PARCIAL") {
    return "Aprovação docente não representa confirmação acadêmica no IdUFF.";
  }
  if (
    status === "RECUSADO" ||
    status === "DUPLICADO" ||
    status === "REDUNDANTE" ||
    status === "ARQUIVADO"
  ) {
    return "Decisão docente sem carga homologada para confirmação institucional.";
  }
  return "Aguardando análise manual. Não representa confirmação no IdUFF.";
}

function institutionalStatusHint(status: string): string {
  const hints: Record<string, string> = {
    SEM_ENCAMINHAMENTO_INSTITUCIONAL:
      "Ainda sem encaminhamento ou confirmação acadêmica institucional.",
    ENCAMINHADO_PARA_TRAMITACAO:
      "Encaminhado manualmente; ainda não confirma carga no IdUFF.",
    AGUARDANDO_CONFIRMACAO_IDUFF:
      "Aprovado no eixo docente e aguardando confirmação do IdUFF.",
    CONFIRMADO_ACADEMICAMENTE:
      "Confirmação acadêmica registrada manualmente no SGI.",
  };
  return hints[status] ?? "Estado institucional informado pelo SGI.";
}

export function StudentCertificateHistory() {
  const [certificates, setCertificates] = useState<StudentCertificate[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [historyQuery, setHistoryQuery] = useState("");
  const [referenceSemester, setReferenceSemester] = useState("");
  const [docenteStatus, setDocenteStatus] = useState("");
  const [historyCursor, setHistoryCursor] = useState<string | null>(null);
  const [nextHistoryCursor, setNextHistoryCursor] = useState<string | null>(null);
  const [revisionsByCertificate, setRevisionsByCertificate] = useState<Record<string, CertificateRevision[]>>({});
  const [timelineByCertificate, setTimelineByCertificate] = useState<Record<string, TimelineEntry[]>>({});
  const [detailsLoadedByCertificate, setDetailsLoadedByCertificate] = useState<Record<string, boolean>>({});
  const [detailsLoadingByCertificate, setDetailsLoadingByCertificate] = useState<Record<string, boolean>>({});
  const historyEndpoint = useMemo(() => {
    const params = new URLSearchParams({ page_size: "25" });
    if (historyQuery.trim()) params.set("q", historyQuery.trim());
    if (referenceSemester.trim()) params.set("reference_semester", referenceSemester.trim());
    if (docenteStatus) params.set("docente_status", docenteStatus);
    if (historyCursor) params.set("cursor", historyCursor);
    return `/sgi/api/academic/certificates/history?${params.toString()}`;
  }, [historyQuery, referenceSemester, docenteStatus, historyCursor]);

  useEffect(() => {
    let isMounted = true;

    async function loadCertificates() {
      setIsLoading(true);
      setFeedback(null);
      try {
        const response = await fetch(historyEndpoint, {
          cache: "no-store",
        });
        const payload: unknown = await response.json().catch(() => null);
        if (!response.ok) {
          throw new Error(readErrorMessage(payload));
        }
        const historyItems = reportHistoryItems(payload);
        if (!historyItems) {
          throw new Error(UNEXPECTED_CERTIFICATES_RESPONSE_MESSAGE);
        }
        if (isMounted) {
          setCertificates(historyItems);
          setNextHistoryCursor(
            typeof payload === "object" && payload !== null && "page" in payload
              ? ((payload as { page?: { next_cursor?: string | null } }).page?.next_cursor ?? null)
              : null,
          );
          setRevisionsByCertificate({});
          setTimelineByCertificate({});
          setDetailsLoadedByCertificate({});
        }
      } catch (error) {
        if (isMounted) {
          setFeedback({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Não foi possível carregar seus certificados submetidos.",
          });
          setCertificates([]);
        }
      } finally {
        if (isMounted) {
          setIsLoading(false);
        }
      }
    }

    loadCertificates();
    window.addEventListener("sgi:certificate-submitted", loadCertificates);

    return () => {
      isMounted = false;
      window.removeEventListener("sgi:certificate-submitted", loadCertificates);
    };
  }, [historyEndpoint]);

  async function loadCertificateDetails(certificate: StudentCertificate) {
    if (detailsLoadingByCertificate[certificate.certificate_id]) return;
    setDetailsLoadingByCertificate((current) => ({ ...current, [certificate.certificate_id]: true }));
    setFeedback(null);
    try {
      const encoded = encodeURIComponent(certificate.certificate_id);
      const [revisionsResponse, timelineResponse] = await Promise.all([
        fetch(`/sgi/api/academic/certificates/${encoded}/revisions`, { cache: "no-store" }),
        fetch(`/sgi/api/academic/certificates/${encoded}/timeline`, { cache: "no-store" }),
      ]);
      const revisions = revisionsResponse.ok ? (await revisionsResponse.json() as CertificateRevision[]) : [];
      const timeline = timelineResponse.ok ? (await timelineResponse.json() as TimelineEntry[]) : [];
      if (!revisionsResponse.ok || !timelineResponse.ok) throw new Error("Não foi possível carregar os detalhes do certificado.");
      const currentRevision = revisions.find((revision) => revision.is_current) ?? revisions[0];
      if (currentRevision) {
        setCertificates((current) => current.map((item) => item.certificate_id === certificate.certificate_id ? {
          ...item,
          activity_title: currentRevision.activity_title,
          declared_hours: currentRevision.declared_hours,
          realization_month: currentRevision.realization_month,
          realization_year: currentRevision.realization_year,
          reference_semester: currentRevision.reference_semester,
          responsible_institution: currentRevision.responsible_institution,
          proof_type: currentRevision.proof_type,
          original_filename: currentRevision.original_filename,
          revision_id: currentRevision.revision_id,
          revision_number: currentRevision.revision_number,
          project_condition: currentRevision.project_condition,
          project_name: currentRevision.project_name,
          scholarship_condition: currentRevision.scholarship_condition,
          files: currentRevision.files,
        } : item));
      }
      setRevisionsByCertificate((current) => ({ ...current, [certificate.certificate_id]: revisions }));
      setTimelineByCertificate((current) => ({ ...current, [certificate.certificate_id]: timeline }));
      setDetailsLoadedByCertificate((current) => ({ ...current, [certificate.certificate_id]: true }));
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível carregar os detalhes do certificado." });
    } finally {
      setDetailsLoadingByCertificate((current) => ({ ...current, [certificate.certificate_id]: false }));
    }
  }

  return (
    <section
      id="student-certificate-history"
      className="registration-form"
      aria-labelledby="student-certificate-history-title"
    >
      <div>
        <p className="card-label">Histórico do aluno</p>
        <h2 id="student-certificate-history-title">Certificados submetidos</h2>
        <p className="field-hint">
          Lista dos certificados já enviados pelo aluno autenticado ao SGI.
        </p>
      </div>

      <form className="certificate-forwarding-form" onSubmit={(event) => { event.preventDefault(); setHistoryCursor(null); }}>
        <label className="field-label" htmlFor="history-query">Buscar no histórico</label>
        <input id="history-query" value={historyQuery} onChange={(event) => setHistoryQuery(event.target.value)} placeholder="Nome, matrícula ou atividade" />
        <label className="field-label" htmlFor="history-semester">Semestre</label>
        <input id="history-semester" value={referenceSemester} onChange={(event) => setReferenceSemester(event.target.value)} placeholder="AAAA.1" />
        <label className="field-label" htmlFor="history-docente-status">Estado docente</label>
        <select id="history-docente-status" value={docenteStatus} onChange={(event) => { setDocenteStatus(event.target.value); setHistoryCursor(null); }}>
          <option value="">Todos</option>
          <option value="SUBMETIDO">Submetido</option>
          <option value="EM_ANALISE">Em análise</option>
          <option value="VALIDADO">Validado</option>
          <option value="RECUSADO">Recusado</option>
        </select>
        <button type="submit">Aplicar filtros</button>
      </form>

      {isLoading ? (
        <p className="form-feedback success" role="status">
          Carregando certificados submetidos...
        </p>
      ) : null}
      {nextHistoryCursor ? <button type="button" onClick={() => { setHistoryCursor(nextHistoryCursor); setNextHistoryCursor(null); }}>Carregar próxima página</button> : null}

      {feedback ? (
        <p className="form-feedback error" role="alert">
          {feedback.message}
        </p>
      ) : null}

      {!isLoading && !feedback && certificates.length === 0 ? (
        <p className="form-feedback success" role="status">
          Nenhum certificado submetido até o momento.
        </p>
      ) : null}

      {certificates.length > 0 ? (
        <ul className="certificate-history-list">
          {certificates.map((certificate) => (
            <li key={certificate.certificate_id} className="certificate-history-item">
              <div>
                <h3>{certificate.activity_title}</h3>
                <p>
                  {categoryAndSubtypeLabel(certificate)} ·{" "}
                  {certificate.declared_hours}h · {certificate.reference_semester}
                </p>
              </div>
              <button type="button" onClick={() => { void loadCertificateDetails(certificate); }} disabled={detailsLoadingByCertificate[certificate.certificate_id]}>
                {detailsLoadingByCertificate[certificate.certificate_id] ? "Carregando detalhes..." : detailsLoadedByCertificate[certificate.certificate_id] ? "Atualizar detalhes" : "Ver detalhes"}
              </button>
              <dl className="certificate-history-details">
                <div>
                  <dt>Instituição/projeto</dt>
                  <dd>{certificate.responsible_institution}</dd>
                </div>
                <div>
                  <dt>Projeto</dt>
                  <dd>
                    {certificate.project_condition === "COM_PROJETO"
                      ? certificate.project_name
                      : certificate.project_condition === "SEM_PROJETO"
                        ? "Sem projeto"
                        : "Informação histórica desconhecida"}
                  </dd>
                </div>
                <div>
                  <dt>Bolsa</dt>
                  <dd>
                    {certificate.scholarship_condition === "COM_BOLSA"
                      ? "Com bolsa"
                      : certificate.scholarship_condition === "SEM_BOLSA"
                        ? "Sem bolsa"
                        : "Informação histórica desconhecida"}
                  </dd>
                </div>
                <div>
                  <dt>Realização</dt>
                  <dd>
                    {certificate.realization_year > 0
                      ? realizationPeriodLabel(certificate.realization_month, certificate.realization_year)
                      : "Período histórico não informado"}
                  </dd>
                </div>
                <div>
                  <dt>Comprovante</dt>
                  <dd>{certificate.proof_type}</dd>
                </div>
                <div>
                  <dt>Submissão</dt>
                  <dd>{submittedAtLabel(certificate.submitted_at)}</dd>
                </div>
                <div>
                  <dt>Arquivo</dt>
                  <dd>{certificate.original_filename}</dd>
                </div>
                <div>
                  <dt>Eixo docente</dt>
                  <dd>
                    <span className="certificate-status-label">
                      {certificate.withdrawn_at ? "Retirada pelo aluno" : docenteStatusLabel(certificate.docente_status)}
                    </span>
                    <span className="certificate-status-hint">
                      {certificate.withdrawn_at ? "Retirada registrada sem apagar a trilha e sem decisão docente." : docenteStatusHint(certificate.docente_status)}
                    </span>
                  </dd>
                </div>
                <div>
                  <dt>Eixo institucional</dt>
                  <dd>
                    <span className="certificate-status-label">
                      {institutionalStatusLabel(certificate.institutional_status)}
                    </span>
                    <span className="certificate-status-hint">
                      {institutionalStatusHint(certificate.institutional_status)}
                    </span>
                  </dd>
                </div>
              </dl>
              <section aria-label={`Histórico de revisões de ${certificate.activity_title}`}>
                <h4>Histórico de revisões</h4>
                {(revisionsByCertificate[certificate.certificate_id] ?? []).length ? (
                  <ol>
                    {revisionsByCertificate[certificate.certificate_id].map((revision) => (
                      <li key={revision.revision_id}>
                        Revisão {revision.revision_number}{revision.is_current ? " — atual" : ""} · {submittedAtLabel(revision.submitted_at)} ·{" "}
                        <ol>{(revision.files ?? []).map((file) => (
                          <li key={file.file_id}><a
                            href={`/sgi/api/academic/certificates/${encodeURIComponent(certificate.certificate_id)}/revisions/${encodeURIComponent(revision.revision_id)}/files/${encodeURIComponent(file.file_id)}`}
                          >{file.original_filename}</a></li>
                        ))}</ol>
                      </li>
                    ))}
                  </ol>
                ) : <p>Nenhuma revisão disponível.</p>}
              </section>
              <section aria-label={`Linha do tempo acadêmica de ${certificate.activity_title}`}>
                <h4>Linha do tempo acadêmica</h4>
                {(timelineByCertificate[certificate.certificate_id] ?? []).length ? (
                  <ol>
                    {timelineByCertificate[certificate.certificate_id].map((entry) => (
                      <li key={entry.event_id}>
                        <strong>Eixo {entry.axis === "DOCENTE" ? "docente" : "institucional"}</strong>: {entry.new_state} · {entry.author_name ?? "Autoria não identificada"} · {submittedAtLabel(entry.occurred_at)}
                        {entry.reason ? ` — ${entry.reason}` : ""}
                      </li>
                    ))}
                  </ol>
                ) : <p>Nenhuma transição acadêmica registrada.</p>}
              </section>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
