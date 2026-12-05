"use client";

import { useEffect, useMemo, useState } from "react";

type Binding = {
  binding_id: string;
  enrollment_raw: string;
  status: "PENDING_CONFIRMATION" | "CONFIRMED" | "REJECTED";
  derivation_status: string;
  derivation_rule: string;
  derived_data: Record<string, unknown>;
  course_id: string | null;
  initial_grade_id: string | null;
  current_grade_id: string | null;
  rejection_reason: string | null;
  state_version: number;
};

type ValidatorCourse = { course_id: string; name: string; code: string; active: boolean };
type Grade = { grade_id: string; name: string; active: boolean };
type CourseOption = ValidatorCourse & { grades: Grade[] };

type Migration = {
  request_id: string;
  binding_id: string;
  course_id: string;
  source_grade_id: string;
  target_grade_id: string;
  state: "REQUESTED" | "NEEDS_INFORMATION" | "APPROVED" | "REJECTED" | "CANCELLED";
  justification: string;
  student_complement: string | null;
  requested_at: string;
  decision_justification: string | null;
  state_version: number;
};

type Submission = {
  submission_id: string;
  student_user_id: string;
  binding_id: string;
  course_id: string;
  grade_id: string;
  activity_id: string;
  activity_version_id: string;
  form_data: Record<string, unknown>;
  observations: string | null;
  status: "DRAFT" | "SUBMITTED" | "UNDER_REVIEW" | "NEEDS_INFORMATION" | "APPROVED" | "REJECTED" | "CANCELLED";
  state_version: number;
  submitted_at: string | null;
  decided_at: string | null;
  recognized_hours: number;
  decision_reason: string | null;
};

type Evidence = {
  evidence_id: string;
  original_filename: string;
  extension: string;
  size_bytes: number;
  mime_type: string;
  replaces_evidence_id?: string | null;
};

type TimelineEntry = {
  event_id: string;
  event_type: string;
  previous_status: string | null;
  new_status: string;
  occurred_at: string;
  state_version: number;
};

type Snapshot = {
  snapshot_id: string;
  outcome: string;
  recognized_hours: number;
  decided_at: string;
};

type ComplementRequest = {
  request_id: string;
  requested_at: string;
  requested_form_fields: string[];
  request_evidence: boolean;
  request_observations: boolean;
  instruction: string;
  round_number: number;
  response_id: string | null;
  responded_at: string | null;
  response_form_data: Record<string, unknown> | null;
  response_observations: string | null;
  response_evidence_id: string | null;
};

type Feedback = { kind: "error" | "success"; message: string } | null;

const formFieldLabels: Record<string, string> = {
  activity_title: "nome da atividade",
  declared_hours: "carga horária declarada",
  realization_month: "mês de realização",
  realization_year: "ano de realização",
  reference_semester: "semestre de referência",
  institution: "instituição ou projeto responsável",
  proof_type: "tipo do comprovante",
};

const editableComplementFields = new Set([
  "declared_hours",
  "realization_month",
  "realization_year",
  "reference_semester",
  "institution",
  "proof_type",
]);

class ApiRequestError extends Error {
  constructor(
    readonly status: number,
    readonly code: string | null,
    message: string,
  ) {
    super(message);
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringValue(value: unknown, fallback = "") {
  return typeof value === "string" ? value : fallback;
}

function numberValue(value: unknown, fallback = 0) {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function errorPayload(payload: unknown, status: number, fallback: string): ApiRequestError {
  const detail = isRecord(payload) ? payload.detail : null;
  const detailRecord = isRecord(detail) ? detail : null;
  const code = detailRecord ? stringValue(detailRecord.code, "") || null : null;
  const message = detailRecord
    ? stringValue(detailRecord.message, fallback)
    : typeof detail === "string"
      ? detail
      : fallback;
  return new ApiRequestError(status, code, message);
}

function errorLabel(error: unknown, fallback: string) {
  if (!(error instanceof ApiRequestError)) return fallback;
  const statusLabel: Record<number, string> = {
    403: "Acesso não autorizado",
    404: "Recurso não encontrado",
    409: "Conflito de estado",
    412: "Versão desatualizada",
  };
  const prefix = statusLabel[error.status] ?? `Erro HTTP ${error.status}`;
  return `${prefix}${error.code ? ` · ${error.code}` : ""}: ${error.message}`;
}

async function getJson(path: string, fallback: string): Promise<unknown> {
  const response = await fetch(path, { cache: "no-store" });
  const payload = await response.json().catch(() => null);
  if (!response.ok) throw errorPayload(payload, response.status, fallback);
  return payload;
}

async function postJson(path: string, body: Record<string, unknown>, fallback: string) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
    cache: "no-store",
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) throw errorPayload(payload, response.status, fallback);
  return payload;
}

function normalizeBinding(value: unknown): Binding | null {
  if (!isRecord(value) || !stringValue(value.binding_id)) return null;
  return {
    binding_id: stringValue(value.binding_id),
    enrollment_raw: stringValue(value.enrollment_raw),
    status: stringValue(value.status) as Binding["status"],
    derivation_status: stringValue(value.derivation_status),
    derivation_rule: stringValue(value.derivation_rule),
    derived_data: isRecord(value.derived_data) ? value.derived_data : {},
    course_id: typeof value.course_id === "string" ? value.course_id : null,
    initial_grade_id: typeof value.initial_grade_id === "string" ? value.initial_grade_id : null,
    current_grade_id: typeof value.current_grade_id === "string" ? value.current_grade_id : null,
    rejection_reason: typeof value.rejection_reason === "string" ? value.rejection_reason : null,
    state_version: numberValue(value.state_version, 1),
  };
}

function normalizeMigration(value: unknown): Migration | null {
  if (!isRecord(value) || !stringValue(value.request_id)) return null;
  return {
    request_id: stringValue(value.request_id),
    binding_id: stringValue(value.binding_id),
    course_id: stringValue(value.course_id),
    source_grade_id: stringValue(value.source_grade_id),
    target_grade_id: stringValue(value.target_grade_id),
    state: stringValue(value.state) as Migration["state"],
    justification: stringValue(value.justification),
    student_complement: typeof value.student_complement === "string" ? value.student_complement : null,
    requested_at: stringValue(value.requested_at),
    decision_justification: typeof value.decision_justification === "string" ? value.decision_justification : null,
    state_version: numberValue(value.state_version, 1),
  };
}

function normalizeSubmission(value: unknown): Submission | null {
  if (!isRecord(value) || !stringValue(value.submission_id)) return null;
  return {
    submission_id: stringValue(value.submission_id),
    student_user_id: stringValue(value.student_user_id),
    binding_id: stringValue(value.binding_id),
    course_id: stringValue(value.course_id),
    grade_id: stringValue(value.grade_id),
    activity_id: stringValue(value.activity_id),
    activity_version_id: stringValue(value.activity_version_id),
    form_data: isRecord(value.form_data) ? value.form_data : {},
    observations: typeof value.observations === "string" ? value.observations : null,
    status: stringValue(value.status) as Submission["status"],
    state_version: numberValue(value.state_version, 1),
    submitted_at: typeof value.submitted_at === "string" ? value.submitted_at : null,
    decided_at: typeof value.decided_at === "string" ? value.decided_at : null,
    recognized_hours: numberValue(value.recognized_hours),
    decision_reason: typeof value.decision_reason === "string" ? value.decision_reason : null,
  };
}

function statusLabel(status: string) {
  const labels: Record<string, string> = {
    PENDING_CONFIRMATION: "Pendente de confirmação",
    CONFIRMED: "Confirmado",
    REJECTED: "Rejeitado",
    REQUESTED: "Solicitada",
    NEEDS_INFORMATION: "Aguardando informação",
    APPROVED: "Aprovada",
    SUBMITTED: "Enviada",
    UNDER_REVIEW: "Em análise",
    CANCELLED: "Cancelada",
    DRAFT: "Rascunho",
  };
  return labels[status] ?? status;
}

function formatDate(value: string | null) {
  if (!value) return "Não informado";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" }).format(date);
}

function feedbackMessage(feedback: Feedback) {
  return feedback?.message ?? "";
}

export function ValidatorAcademicDecisionWorkspace() {
  const [bindings, setBindings] = useState<Binding[]>([]);
  const [authorizedCourses, setAuthorizedCourses] = useState<ValidatorCourse[]>([]);
  const [catalogCourses, setCatalogCourses] = useState<CourseOption[]>([]);
  const [bindingDrafts, setBindingDrafts] = useState<Record<string, { courseId: string; gradeId: string }>>({});
  const [bindingFeedback, setBindingFeedback] = useState<Feedback>(null);
  const [bindingLoading, setBindingLoading] = useState(true);
  const [bindingBusy, setBindingBusy] = useState<string | null>(null);
  const [rejectionReasons, setRejectionReasons] = useState<Record<string, string>>({});

  const [migrations, setMigrations] = useState<Migration[]>([]);
  const [selectedMigrationId, setSelectedMigrationId] = useState<string | null>(null);
  const [migrationJustification, setMigrationJustification] = useState("");
  const [migrationFeedback, setMigrationFeedback] = useState<Feedback>(null);
  const [migrationLoading, setMigrationLoading] = useState(true);
  const [migrationBusy, setMigrationBusy] = useState(false);

  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [selectedSubmissionId, setSelectedSubmissionId] = useState<string | null>(null);
  const [submissionDetail, setSubmissionDetail] = useState<Submission | null>(null);
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [complementRequests, setComplementRequests] = useState<ComplementRequest[]>([]);
  const [submissionFeedback, setSubmissionFeedback] = useState<Feedback>(null);
  const [submissionLoading, setSubmissionLoading] = useState(true);
  const [submissionBusy, setSubmissionBusy] = useState(false);
  const [informationReason, setInformationReason] = useState("");
  const [informationFields, setInformationFields] = useState<string[]>([]);
  const [requestEvidence, setRequestEvidence] = useState(false);
  const [requestObservations, setRequestObservations] = useState(false);
  const [decisionReason, setDecisionReason] = useState("");
  const [decisionOutcome, setDecisionOutcome] = useState<"APPROVED" | "REJECTED">("APPROVED");
  const [recognizedHours, setRecognizedHours] = useState("0");

  useEffect(() => {
    let mounted = true;
    async function loadBindings() {
      setBindingLoading(true);
      setBindingFeedback(null);
      try {
        const [bindingPayload, authorizedPayload] = await Promise.all([
          getJson("/sgi/api/academic/validators/bindings", "Não foi possível carregar os vínculos."),
          getJson("/sgi/api/academic/validators/me/courses", "Não foi possível carregar os Cursos delegados."),
        ]);
        const catalogPayload = await getJson(
          "/sgi/api/academic/admin/rule-version-contexts",
          "Não foi possível carregar as Grades autorizadas.",
        ).catch(() => []);
        if (!mounted) return;
        setBindings(Array.isArray(bindingPayload) ? bindingPayload.map(normalizeBinding).filter((item): item is Binding => item !== null) : []);
        setAuthorizedCourses(Array.isArray(authorizedPayload) ? authorizedPayload as ValidatorCourse[] : []);
        setCatalogCourses(Array.isArray(catalogPayload) ? catalogPayload as CourseOption[] : []);
      } catch (error) {
        if (mounted) setBindingFeedback({ kind: "error", message: errorLabel(error, "Não foi possível carregar a decisão de vínculo.") });
      } finally {
        if (mounted) setBindingLoading(false);
      }
    }
    void loadBindings();
    return () => { mounted = false; };
  }, []);

  useEffect(() => {
    let mounted = true;
    async function loadMigrations() {
      setMigrationLoading(true);
      setMigrationFeedback(null);
      try {
        const payload = await getJson("/sgi/api/academic/validators/migrations", "Não foi possível carregar as migrações.");
        if (!mounted) return;
        const items = Array.isArray(payload) ? payload.map(normalizeMigration).filter((item): item is Migration => item !== null) : [];
        setMigrations(items);
        setSelectedMigrationId((current) => current && items.some((item) => item.request_id === current) ? current : items[0]?.request_id ?? null);
      } catch (error) {
        if (mounted) setMigrationFeedback({ kind: "error", message: errorLabel(error, "Não foi possível carregar as decisões de migração.") });
      } finally {
        if (mounted) setMigrationLoading(false);
      }
    }
    void loadMigrations();
    return () => { mounted = false; };
  }, []);

  useEffect(() => {
    let mounted = true;
    async function loadSubmissions() {
      setSubmissionLoading(true);
      setSubmissionFeedback(null);
      try {
        const payload = await getJson("/sgi/api/academic/validator-submissions", "Não foi possível carregar as Submissões V25.");
        if (!mounted) return;
        const items = Array.isArray(payload) ? payload.map(normalizeSubmission).filter((item): item is Submission => item !== null) : [];
        setSubmissions(items);
        setSelectedSubmissionId((current) => current && items.some((item) => item.submission_id === current) ? current : items[0]?.submission_id ?? null);
      } catch (error) {
        if (mounted) setSubmissionFeedback({ kind: "error", message: errorLabel(error, "Não foi possível carregar as Submissões V25.") });
      } finally {
        if (mounted) setSubmissionLoading(false);
      }
    }
    void loadSubmissions();
    return () => { mounted = false; };
  }, []);

  useEffect(() => {
    if (!selectedSubmissionId) {
      setSubmissionDetail(null);
      setEvidence([]);
      setTimeline([]);
      setSnapshots([]);
      setComplementRequests([]);
      return;
    }
    const submissionId = selectedSubmissionId;
    let mounted = true;
    async function loadSubmission() {
      setSubmissionFeedback(null);
      try {
        const [detailPayload, evidencePayload, timelinePayload, snapshotPayload, complementPayload] = await Promise.all([
          getJson(`/sgi/api/academic/validator-submissions/${encodeURIComponent(submissionId)}`, "Não foi possível abrir a Submissão."),
          getJson(`/sgi/api/academic/validator-submissions/${encodeURIComponent(submissionId)}/evidence`, "Não foi possível carregar os comprovantes."),
          getJson(`/sgi/api/academic/validator-submissions/${encodeURIComponent(submissionId)}/timeline`, "Não foi possível carregar a timeline."),
          getJson(`/sgi/api/academic/validator-submissions/${encodeURIComponent(submissionId)}/snapshots`, "Não foi possível carregar os snapshots."),
          getJson(`/sgi/api/academic/validator-submissions/${encodeURIComponent(submissionId)}/complement-requests`, "Não foi possível carregar o histórico estruturado.").catch(() => []),
        ]);
        if (!mounted) return;
        const detail = normalizeSubmission(detailPayload);
        setSubmissionDetail(detail);
        setEvidence(Array.isArray(evidencePayload) ? evidencePayload as Evidence[] : []);
        setTimeline(Array.isArray(timelinePayload) ? timelinePayload as TimelineEntry[] : []);
        setSnapshots(Array.isArray(snapshotPayload) ? snapshotPayload as Snapshot[] : []);
        setComplementRequests(Array.isArray(complementPayload) ? complementPayload as ComplementRequest[] : []);
        if (detail) setRecognizedHours(String(detail.recognized_hours));
      } catch (error) {
        if (mounted) setSubmissionFeedback({ kind: "error", message: errorLabel(error, "Não foi possível abrir a Submissão.") });
      }
    }
    void loadSubmission();
    return () => { mounted = false; };
  }, [selectedSubmissionId]);

  const scopedCourses = useMemo(() => {
    const allowed = new Set(authorizedCourses.map((course) => course.course_id));
    return catalogCourses.filter((course) => allowed.has(course.course_id));
  }, [authorizedCourses, catalogCourses]);

  function bindingDraft(binding: Binding) {
    const existing = bindingDrafts[binding.binding_id];
    if (existing) return existing;
    const course = scopedCourses.find((item) => item.course_id === binding.course_id) ?? scopedCourses[0];
    return { courseId: binding.course_id ?? course?.course_id ?? "", gradeId: binding.initial_grade_id ?? course?.grades[0]?.grade_id ?? "" };
  }

  function updateBindingDraft(binding: Binding, field: "courseId" | "gradeId", value: string) {
    const current = bindingDraft(binding);
    setBindingDrafts((drafts) => ({ ...drafts, [binding.binding_id]: { ...current, [field]: value } }));
  }

  async function decideBinding(binding: Binding, decision: "CONFIRMED" | "REJECTED") {
    const draft = bindingDraft(binding);
    setBindingBusy(binding.binding_id);
    setBindingFeedback(null);
    try {
      const body: Record<string, unknown> = { decision, course_id: draft.courseId };
      if (decision === "CONFIRMED") {
        body.initial_grade_id = draft.gradeId;
        body.current_grade_id = draft.gradeId;
      } else {
        body.reason = rejectionReasons[binding.binding_id]?.trim() ?? "";
      }
      const payload = await postJson(`/sgi/api/academic/validators/bindings/${encodeURIComponent(binding.binding_id)}/decision`, body, "Não foi possível registrar a decisão de vínculo.");
      const updated = normalizeBinding(payload);
      if (updated) setBindings((items) => items.map((item) => item.binding_id === updated.binding_id ? updated : item));
      setBindingFeedback({ kind: "success", message: decision === "CONFIRMED" ? "Vínculo confirmado pelo Professor delegado." : "Vínculo rejeitado com justificativa." });
    } catch (error) {
      setBindingFeedback({ kind: "error", message: errorLabel(error, "Não foi possível registrar a decisão de vínculo.") });
    } finally {
      setBindingBusy(null);
    }
  }

  const selectedMigration = migrations.find((item) => item.request_id === selectedMigrationId) ?? null;

  async function decideMigration(state: "NEEDS_INFORMATION" | "APPROVED" | "REJECTED") {
    if (!selectedMigration) return;
    setMigrationBusy(true);
    setMigrationFeedback(null);
    try {
      const payload = await postJson(`/sgi/api/academic/validators/migrations/${encodeURIComponent(selectedMigration.request_id)}/decision`, { state, justification: migrationJustification.trim() }, "Não foi possível registrar a decisão de migração.");
      const updated = normalizeMigration(payload);
      if (updated) setMigrations((items) => items.map((item) => item.request_id === updated.request_id ? updated : item));
      setMigrationJustification("");
      setMigrationFeedback({ kind: "success", message: `Migração atualizada para ${statusLabel(state)}.` });
    } catch (error) {
      setMigrationFeedback({ kind: "error", message: errorLabel(error, "Não foi possível registrar a decisão de migração.") });
    } finally {
      setMigrationBusy(false);
    }
  }

  async function refreshSubmission() {
    if (!selectedSubmissionId) return;
    const detailPayload = await getJson(`/sgi/api/academic/validator-submissions/${encodeURIComponent(selectedSubmissionId)}`, "Não foi possível reler a Submissão.");
    const detail = normalizeSubmission(detailPayload);
    setSubmissionDetail(detail);
    if (detail) setSubmissions((items) => items.map((item) => item.submission_id === detail.submission_id ? detail : item));
  }

  async function submissionAction(action: "review" | "request-information" | "decision") {
    if (!selectedSubmissionId) return;
    setSubmissionBusy(true);
    setSubmissionFeedback(null);
    try {
      const body = action === "request-information"
        ? { requested_form_fields: informationFields, request_evidence: requestEvidence, request_observations: requestObservations, instruction: informationReason.trim() }
        : action === "decision"
          ? { outcome: decisionOutcome, recognized_hours: decisionOutcome === "REJECTED" ? 0 : Number(recognizedHours), reason: decisionReason.trim() }
          : {};
      await postJson(`/sgi/api/academic/validator-submissions/${encodeURIComponent(selectedSubmissionId)}/${action}`, body, "Não foi possível atualizar a análise da Submissão.");
      await refreshSubmission();
      setInformationReason("");
      setInformationFields([]);
      setRequestEvidence(false);
      setRequestObservations(false);
      setDecisionReason("");
      setSubmissionFeedback({ kind: "success", message: action === "decision" ? "Decisão final registrada; o agregado está imutável." : "Estado da análise atualizado." });
    } catch (error) {
      setSubmissionFeedback({ kind: "error", message: errorLabel(error, "Não foi possível atualizar a análise da Submissão.") });
    } finally {
      setSubmissionBusy(false);
    }
  }

  return (
    <div className="validator-academic-workspace">
      <section className="registration-form" aria-labelledby="validator-academic-title">
        <p className="card-label">Superfície V1 · same-origin</p>
        <h2 id="validator-academic-title">Decisões acadêmicas do Professor delegado</h2>
        <p className="field-hint">As ações abaixo usam BFFs same-origin e continuam sujeitas à autorização do backend. A interface não cria permissões nem altera Grades diretamente.</p>
      </section>

      <section className="registration-form" aria-labelledby="validator-binding-title">
        <div>
          <p className="card-label">Vínculo acadêmico</p>
          <h2 id="validator-binding-title">Pendências de vínculo no Curso delegado</h2>
          <p className="field-hint">Dados derivados são exibidos como recebidos; Curso e Grade só aparecem como opções do escopo delegado.</p>
        </div>
        {bindingLoading ? <p className="form-feedback success" role="status">Carregando pendências de vínculo...</p> : null}
        {bindingFeedback ? <p className={`form-feedback ${bindingFeedback.kind}`} role={bindingFeedback.kind === "error" ? "alert" : "status"}>{feedbackMessage(bindingFeedback)}</p> : null}
        {!bindingLoading && !bindingFeedback?.kind.includes("error") && bindings.length === 0 ? <p className="form-feedback success" role="status">Nenhum vínculo pendente no escopo delegado.</p> : null}
        <ul className="academic-decision-list">
          {bindings.map((binding) => {
            const draft = bindingDraft(binding);
            const selectedCourse = scopedCourses.find((course) => course.course_id === draft.courseId);
            const isPending = binding.status === "PENDING_CONFIRMATION";
            return (
              <li key={binding.binding_id} className="academic-decision-card">
                <div>
                  <h3>{binding.enrollment_raw || "Matrícula não informada"}</h3>
                  <p className="field-hint">Estado: {statusLabel(binding.status)} · Derivação: {binding.derivation_status} · state_version {binding.state_version}</p>
                </div>
                <dl className="academic-decision-details">
                  <div><dt>Regra de derivação</dt><dd>{binding.derivation_rule || "Não informada pelo backend"}</dd></div>
                  {Object.entries(binding.derived_data).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value === null ? "Não determinado" : String(value)}</dd></div>)}
                </dl>
                {binding.rejection_reason ? <p className="form-feedback warning" role="status">Motivo: {binding.rejection_reason}</p> : null}
                {isPending ? (
                  <div className="academic-decision-form">
                    <label className="form-field"><span className="field-label">Curso autorizado</span><select value={draft.courseId} onChange={(event) => updateBindingDraft(binding, "courseId", event.target.value)} disabled={bindingBusy === binding.binding_id}><option value="">Selecione um Curso delegado</option>{scopedCourses.map((course) => <option key={course.course_id} value={course.course_id}>{course.name} · {course.code}</option>)}</select></label>
                    <label className="form-field"><span className="field-label">Grade inicial e atual</span><select value={draft.gradeId} onChange={(event) => updateBindingDraft(binding, "gradeId", event.target.value)} disabled={bindingBusy === binding.binding_id || !selectedCourse}><option value="">Selecione uma Grade autorizada</option>{selectedCourse?.grades.map((grade) => <option key={grade.grade_id} value={grade.grade_id}>{grade.name}</option>)}</select></label>
                    {!selectedCourse?.grades.length ? <p className="field-hint">Nenhuma Grade autorizada foi retornada pelo backend para este Curso; a confirmação permanece bloqueada.</p> : null}
                    <label className="form-field"><span className="field-label">Justificativa para rejeitar</span><textarea value={rejectionReasons[binding.binding_id] ?? ""} onChange={(event) => setRejectionReasons((items) => ({ ...items, [binding.binding_id]: event.target.value }))} disabled={bindingBusy === binding.binding_id} placeholder="Obrigatória somente para rejeição." /></label>
                    <div className="academic-decision-actions"><button type="button" onClick={() => void decideBinding(binding, "CONFIRMED")} disabled={bindingBusy === binding.binding_id || !draft.courseId || !draft.gradeId}>Confirmar vínculo</button><button type="button" className="secondary-action" onClick={() => void decideBinding(binding, "REJECTED")} disabled={bindingBusy === binding.binding_id || !(rejectionReasons[binding.binding_id] ?? "").trim()}>Rejeitar vínculo</button></div>
                  </div>
                ) : <p className="field-hint">Decisão final imutável nesta superfície.</p>}
              </li>
            );
          })}
        </ul>
      </section>

      <section className="registration-form" aria-labelledby="validator-migration-title">
        <div><p className="card-label">Migração curricular individual</p><h2 id="validator-migration-title">Solicitações do Curso delegado</h2><p className="field-hint">Cada solicitação é aberta e decidida individualmente. A Grade atual só é atualizada pelo backend após APPROVED.</p></div>
        {migrationLoading ? <p className="form-feedback success" role="status">Carregando solicitações de migração...</p> : null}
        {migrationFeedback ? <p className={`form-feedback ${migrationFeedback.kind}`} role={migrationFeedback.kind === "error" ? "alert" : "status"}>{feedbackMessage(migrationFeedback)}</p> : null}
        {!migrationLoading && migrations.length === 0 ? <p className="form-feedback success" role="status">Nenhuma solicitação no escopo delegado.</p> : null}
        {migrations.length > 0 ? <div className="academic-review-grid"><div><h3>Solicitações</h3><ul className="academic-decision-list">{migrations.map((migration) => <li key={migration.request_id} className="academic-decision-card"><button type="button" className="secondary-action" onClick={() => setSelectedMigrationId(migration.request_id)} aria-pressed={selectedMigrationId === migration.request_id}>Abrir {migration.request_id}</button><p className="field-hint">{statusLabel(migration.state)} · Grade {migration.source_grade_id} → {migration.target_grade_id}</p></li>)}</ul></div>{selectedMigration ? <div className="academic-detail-panel"><h3>Detalhe da migração</h3><dl className="academic-decision-details"><div><dt>Solicitação</dt><dd>{selectedMigration.request_id}</dd></div><div><dt>Curso</dt><dd>{selectedMigration.course_id}</dd></div><div><dt>Estado</dt><dd>{statusLabel(selectedMigration.state)}</dd></div><div><dt>Justificativa do Aluno</dt><dd>{selectedMigration.justification}</dd></div><div><dt>Complemento</dt><dd>{selectedMigration.student_complement ?? "Não informado"}</dd></div><div><dt>state_version</dt><dd>{selectedMigration.state_version}</dd></div></dl>{selectedMigration.state === "REQUESTED" || selectedMigration.state === "NEEDS_INFORMATION" ? <><label className="form-field"><span className="field-label">Justificativa da decisão</span><textarea value={migrationJustification} onChange={(event) => setMigrationJustification(event.target.value)} disabled={migrationBusy} placeholder="Obrigatória para qualquer transição." /></label><div className="academic-decision-actions"><button type="button" onClick={() => void decideMigration("NEEDS_INFORMATION")} disabled={migrationBusy || !migrationJustification.trim()}>Solicitar informação</button><button type="button" onClick={() => void decideMigration("APPROVED")} disabled={migrationBusy || !migrationJustification.trim()}>Aprovar migração</button><button type="button" className="secondary-action" onClick={() => void decideMigration("REJECTED")} disabled={migrationBusy || !migrationJustification.trim()}>Rejeitar migração</button></div></> : <p className="form-feedback warning" role="status">Estado final: esta decisão não pode ser editada.</p>}</div> : null}</div> : null}
      </section>

      <section className="registration-form" aria-labelledby="validator-submission-title">
        <div><p className="card-label">Agregado V25 · Submissão</p><h2 id="validator-submission-title">Avaliação de Submissões delegadas</h2><p className="field-hint">Esta é a superfície V25. Ela não reutiliza `certificate_id` nem a tela legada de certificados.</p></div>
        {submissionLoading ? <p className="form-feedback success" role="status">Carregando Submissões...</p> : null}
        {submissionFeedback ? <p className={`form-feedback ${submissionFeedback.kind}`} role={submissionFeedback.kind === "error" ? "alert" : "status"}>{feedbackMessage(submissionFeedback)}</p> : null}
        {!submissionLoading && submissions.length === 0 ? <p className="form-feedback success" role="status">Nenhuma Submissão no escopo delegado.</p> : null}
        {submissions.length > 0 ? <div className="academic-review-grid"><div><h3>Submissões</h3><ul className="academic-decision-list">{submissions.map((submission) => <li key={submission.submission_id} className="academic-decision-card"><button type="button" className="secondary-action" onClick={() => setSelectedSubmissionId(submission.submission_id)} aria-pressed={selectedSubmissionId === submission.submission_id}>Abrir {submission.submission_id}</button><p className="field-hint">{statusLabel(submission.status)} · Grade {submission.grade_id} · state_version {submission.state_version}</p></li>)}</ul></div>{submissionDetail ? <div className="academic-detail-panel"><h3>Detalhe da Submissão</h3><dl className="academic-decision-details"><div><dt>Atividade</dt><dd>{submissionDetail.activity_id} · versão {submissionDetail.activity_version_id}</dd></div><div><dt>Curso / Grade</dt><dd>{submissionDetail.course_id} / {submissionDetail.grade_id}</dd></div><div><dt>Estado</dt><dd>{statusLabel(submissionDetail.status)} · state_version {submissionDetail.state_version}</dd></div><div><dt>Observações</dt><dd>{submissionDetail.observations ?? "Nenhuma observação."}</dd></div><div><dt>Horas reconhecidas</dt><dd>{submissionDetail.recognized_hours}h</dd></div></dl><h4>Formulário</h4><pre className="academic-safe-json">{JSON.stringify(submissionDetail.form_data, null, 2)}</pre><h4>Comprovantes mediados</h4>{evidence.length ? <ul className="academic-decision-list">{evidence.map((item) => <li key={item.evidence_id} className="academic-decision-card"><span>{item.original_filename} · {item.mime_type} · {item.size_bytes} bytes{item.replaces_evidence_id ? ` · substitui ${item.replaces_evidence_id}` : ""}</span><a className="secondary-action" href={`/sgi/api/academic/validator-submissions/${encodeURIComponent(submissionDetail.submission_id)}/evidence/${encodeURIComponent(item.evidence_id)}`} target="_blank" rel="noreferrer">Abrir comprovante mediado</a></li>)}</ul> : <p className="field-hint">Nenhum comprovante retornado pelo backend.</p>}<h4>Timeline</h4>{timeline.length ? <ol className="academic-timeline">{timeline.map((item) => <li key={item.event_id}>{item.event_type}: {item.previous_status ?? "—"} → {item.new_status} · v{item.state_version} · {formatDate(item.occurred_at)}</li>)}</ol> : <p className="field-hint">Nenhum evento retornado.</p>}<h4>Snapshots</h4>{snapshots.length ? <ul className="academic-timeline">{snapshots.map((item) => <li key={item.snapshot_id}>{item.outcome} · {item.recognized_hours}h · {formatDate(item.decided_at)}</li>)}</ul> : <p className="field-hint">Nenhum snapshot final retornado.</p>}<h4>Histórico estruturado de complementações</h4>{complementRequests.length ? <ol className="academic-timeline">{[...complementRequests].sort((left, right) => left.round_number - right.round_number).map((item) => <li key={item.request_id}><strong>Rodada {item.round_number}</strong> · {item.response_id ? "respondida" : "pendente"} · {item.instruction}{item.response_observations ? ` · ${item.response_observations}` : ""}{item.response_evidence_id ? ` · comprovante ${item.response_evidence_id}` : ""}{item.response_form_data ? <pre className="academic-safe-json">{JSON.stringify(item.response_form_data, null, 2)}</pre> : null}</li>)}</ol> : <p className="field-hint">Nenhuma rodada estruturada registrada.</p>}{submissionDetail.status === "SUBMITTED" ? <div className="academic-decision-actions"><button type="button" onClick={() => void submissionAction("review")} disabled={submissionBusy}>Iniciar análise</button></div> : null}{submissionDetail.status === "UNDER_REVIEW" ? <div className="academic-decision-form"><fieldset className="form-field"><legend className="field-label">Itens que precisam ser complementados</legend>{Object.keys(submissionDetail.form_data).filter((field) => editableComplementFields.has(field)).map((field) => <label key={field}><input type="checkbox" checked={informationFields.includes(field)} onChange={(event) => setInformationFields((current) => event.target.checked ? [...current, field] : current.filter((item) => item !== field))} disabled={submissionBusy} /> Corrigir {formFieldLabels[field] ?? field}</label>)}<label><input type="checkbox" checked={requestEvidence} onChange={(event) => setRequestEvidence(event.target.checked)} disabled={submissionBusy} /> Enviar ou substituir comprovante</label><label><input type="checkbox" checked={requestObservations} onChange={(event) => setRequestObservations(event.target.checked)} disabled={submissionBusy} /> Fornecer observações adicionais</label></fieldset><label className="form-field"><span className="field-label">Orientação para o aluno</span><textarea value={informationReason} onChange={(event) => setInformationReason(event.target.value)} disabled={submissionBusy} /></label><button type="button" onClick={() => void submissionAction("request-information")} disabled={submissionBusy || !informationReason.trim() || (!informationFields.length && !requestEvidence && !requestObservations)}>Solicitar complementação</button><label className="form-field"><span className="field-label">Resultado final</span><select value={decisionOutcome} onChange={(event) => setDecisionOutcome(event.target.value as "APPROVED" | "REJECTED")} disabled={submissionBusy}><option value="APPROVED">APPROVED</option><option value="REJECTED">REJECTED</option></select></label><label className="form-field"><span className="field-label">Horas reconhecidas</span><input type="number" min="0" value={decisionOutcome === "REJECTED" ? "0" : recognizedHours} onChange={(event) => setRecognizedHours(event.target.value)} disabled={submissionBusy || decisionOutcome === "REJECTED"} /></label><label className="form-field"><span className="field-label">Justificativa da decisão</span><textarea value={decisionReason} onChange={(event) => setDecisionReason(event.target.value)} disabled={submissionBusy} /></label><button type="button" onClick={() => void submissionAction("decision")} disabled={submissionBusy || !decisionReason.trim()}>Registrar decisão final</button></div> : null}{submissionDetail.status === "NEEDS_INFORMATION" ? <p className="form-feedback warning" role="status">Aguardando complemento do Aluno; a decisão permanece indisponível até nova análise.</p> : null}{submissionDetail.status === "APPROVED" || submissionDetail.status === "REJECTED" ? <p className="form-feedback warning" role="status">Decisão final imutável. Edição, nova decisão e sobrescrita de snapshot não são oferecidas.</p> : null}</div> : null}</div> : null}
      </section>
    </div>
  );
}
