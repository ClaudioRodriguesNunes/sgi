"use client";

import { ChangeEvent, FormEvent, useEffect, useMemo, useState } from "react";

type Binding = { status: "PENDING_CONFIRMATION" | "CONFIRMED" | "REJECTED"; course_id: string | null; current_grade_id: string | null };
type Activity = { activity_id: string; name: string; description: string | null; required_hours: number; state: string };
type Rule = { rule_kind: string; rule_content: Record<string, unknown> };
type Catalog = { version: { activity_version_id: string; version_number: number; checksum: string } | null; items: Array<{ name: string; description: string | null; rules: Rule[] }>; global_rules: Rule[] };
type SubmissionStatus = "DRAFT" | "SUBMITTED" | "UNDER_REVIEW" | "NEEDS_INFORMATION" | "APPROVED" | "REJECTED" | "CANCELLED";
type Submission = { submission_id: string; course_id: string; grade_id: string; activity_id: string; activity_version_id: string; form_data: Record<string, unknown>; observations: string | null; status: SubmissionStatus; state_version: number; recognized_hours: number; decision_reason: string | null; created_at: string; submitted_at: string | null; decided_at: string | null };
type Evidence = { evidence_id: string; original_filename: string; size_bytes: number; mime_type: string; replaces_evidence_id?: string | null; complement_request_id?: string | null };
type ComplementRequest = { request_id: string; requested_form_fields: string[]; request_evidence: boolean; request_observations: boolean; instruction: string; round_number: number; response_id: string | null };
type TimelineEntry = { event_id: string; event_type: string; previous_status: string | null; new_status: string; reason: string | null; occurred_at: string };
type Snapshot = { snapshot_id: string; outcome: string; recognized_hours: number; snapshot: Record<string, unknown>; decided_at: string };

const formFieldLabels: Record<string, string> = {
  activity_title: "nome da atividade",
  declared_hours: "carga horária declarada",
  realization_month: "mês de realização",
  realization_year: "ano de realização",
  reference_semester: "semestre de referência",
  institution: "instituição ou projeto responsável",
  proof_type: "tipo do comprovante",
};

const editableComplementFields = [
  "declared_hours",
  "realization_month",
  "realization_year",
  "reference_semester",
  "institution",
  "proof_type",
] as const;

const statusLabels: Record<SubmissionStatus, string> = {
  DRAFT: "Rascunho",
  SUBMITTED: "Enviada",
  UNDER_REVIEW: "Em análise",
  NEEDS_INFORMATION: "Aguardando informação do aluno",
  APPROVED: "Aprovada",
  REJECTED: "Rejeitada",
  CANCELLED: "Cancelada",
};

function errorMessage(payload: unknown, fallback: string) {
  if (typeof payload === "object" && payload !== null && "detail" in payload) {
    const detail = payload.detail;
    if (typeof detail === "string") return detail;
    if (typeof detail === "object" && detail !== null && "message" in detail && typeof detail.message === "string") return detail.message;
  }
  return fallback;
}

function formatDate(value: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" }).format(date);
}

function isAllowedFile(file: File) {
  const name = file.name.toLowerCase();
  return [".pdf", ".jpg", ".jpeg", ".png"].some((extension) => name.endsWith(extension));
}

async function hasExpectedSignature(file: File) {
  const bytes = new Uint8Array(await file.slice(0, 8).arrayBuffer());
  const name = file.name.toLowerCase();
  if (name.endsWith(".pdf")) return new TextDecoder().decode(bytes.slice(0, 5)) === "%PDF-";
  if (name.endsWith(".png")) return bytes.length >= 8 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47;
  if (name.endsWith(".jpg") || name.endsWith(".jpeg")) return bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff;
  return false;
}

export function StudentSubmissionWorkspace() {
  const [binding, setBinding] = useState<Binding | null>(null);
  const [activities, setActivities] = useState<Activity[]>([]);
  const [selectedActivityId, setSelectedActivityId] = useState("");
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [submissions, setSubmissions] = useState<Submission[]>([]);
  const [selectedEditableSubmissionId, setSelectedEditableSubmissionId] = useState<string | null>(null);
  const [details, setDetails] = useState<Record<string, { evidence: Evidence[]; timeline: TimelineEntry[]; snapshots: Snapshot[] }>>({});
  const [complementRequest, setComplementRequest] = useState<ComplementRequest | null>(null);
  const [form, setForm] = useState({ declared_hours: "", realization_month: "", realization_year: "", reference_semester: "", institution: "", proof_type: "" });
  const [observations, setObservations] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ kind: "error" | "success"; message: string } | null>(null);

  const selectedActivity = useMemo(() => activities.find((item) => item.activity_id === selectedActivityId) ?? null, [activities, selectedActivityId]);
  const editableSubmissions = useMemo(
    () => submissions.filter((item) => item.status === "DRAFT" || item.status === "NEEDS_INFORMATION"),
    [submissions],
  );
  const editableSubmission = useMemo(() => {
    if (editableSubmissions.length === 1) return editableSubmissions[0];
    return editableSubmissions.find((item) => item.submission_id === selectedEditableSubmissionId) ?? null;
  }, [editableSubmissions, selectedEditableSubmissionId]);
  const pendingComplement = editableSubmission?.status === "NEEDS_INFORMATION" ? editableSubmission : null;
  const unsupportedRequestedFields = useMemo(
    () => (complementRequest?.requested_form_fields ?? []).filter(
      (field) => !(editableComplementFields as readonly string[]).includes(field),
    ),
    [complementRequest],
  );
  const canCreate = binding?.status === "CONFIRMED";

  async function loadWorkspace() {
    setLoading(true);
    setFeedback(null);
    try {
      const bindingResponse = await fetch("/sgi/api/academic/binding", { cache: "no-store" });
      const bindingPayload: unknown = await bindingResponse.json().catch(() => null);
      const nextBinding = bindingResponse.status === 404 ? null : bindingPayload as Binding;
      if (bindingResponse.status !== 404 && !bindingResponse.ok) {
        throw new Error(errorMessage(bindingPayload, "Não foi possível carregar o contexto acadêmico."));
      }
      setBinding(nextBinding);
      const [activitiesResponse, submissionsResponse] = await Promise.all([
        nextBinding?.status === "CONFIRMED" && nextBinding.course_id && nextBinding.current_grade_id
          ? fetch(`/sgi/api/academic/catalog/courses/${encodeURIComponent(nextBinding.course_id)}/grades/${encodeURIComponent(nextBinding.current_grade_id)}/activities`, { cache: "no-store" })
          : Promise.resolve(null),
        fetch("/sgi/api/academic/submissions", { cache: "no-store" }),
      ]);
      const activitiesPayload: unknown = activitiesResponse ? await activitiesResponse.json().catch(() => null) : null;
      const submissionsPayload: unknown = await submissionsResponse.json().catch(() => null);
      if (!submissionsResponse.ok) throw new Error(errorMessage(submissionsPayload, "Não foi possível carregar o histórico de Submissões."));
      const nextSubmissions = Array.isArray(submissionsPayload) ? submissionsPayload as Submission[] : [];
      setSubmissions(nextSubmissions);
      const nextEditable = nextSubmissions.filter((item) => item.status === "DRAFT" || item.status === "NEEDS_INFORMATION");
      setSelectedEditableSubmissionId((current) => current && nextEditable.some((item) => item.submission_id === current)
        ? current
        : nextEditable.length === 1 ? nextEditable[0].submission_id : null);
      if (activitiesResponse === null) {
        setActivities([]);
        setLoading(false);
        return;
      }
      if (!activitiesResponse.ok) {
        if (!nextEditable.some((item) => item.status === "NEEDS_INFORMATION")) {
          throw new Error(errorMessage(activitiesPayload, "Não foi possível consultar as ACs aplicáveis."));
        }
        setFeedback({ kind: "error", message: errorMessage(activitiesPayload, "O catálogo atual está indisponível; a complementação histórica continua disponível.") });
      } else {
        setActivities(Array.isArray(activitiesPayload) ? activitiesPayload as Activity[] : []);
      }
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível carregar o fluxo acadêmico." });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void loadWorkspace(); }, []);

  useEffect(() => {
    if (pendingComplement || !binding?.course_id || !binding.current_grade_id || !selectedActivityId) {
      setCatalog(null);
      return;
    }
    let mounted = true;
    void fetch(`/sgi/api/academic/catalog/courses/${encodeURIComponent(binding.course_id)}/grades/${encodeURIComponent(binding.current_grade_id)}/activities/${encodeURIComponent(selectedActivityId)}/catalog`, { cache: "no-store" })
      .then(async (response) => {
        const payload: unknown = await response.json().catch(() => null);
        if (!response.ok) throw new Error(errorMessage(payload, "Não foi possível consultar as regras da AC."));
        if (mounted) setCatalog(payload as Catalog);
      })
      .catch((error: unknown) => { if (mounted) setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível consultar as regras da AC." }); });
    return () => { mounted = false; };
  }, [binding?.course_id, binding?.current_grade_id, pendingComplement, selectedActivityId]);

  useEffect(() => {
    if (!pendingComplement) {
      setComplementRequest(null);
      return;
    }
    setSelectedActivityId(pendingComplement.activity_id);
    const data = pendingComplement.form_data;
    setForm({
      declared_hours: data.declared_hours == null ? "" : String(data.declared_hours),
      realization_month: data.realization_month == null ? "" : String(data.realization_month),
      realization_year: data.realization_year == null ? "" : String(data.realization_year),
      reference_semester: typeof data.reference_semester === "string" ? data.reference_semester : "",
      institution: typeof data.institution === "string" ? data.institution : "",
      proof_type: typeof data.proof_type === "string" ? data.proof_type : "",
    });
    let mounted = true;
    void Promise.all([
      fetch(`/sgi/api/academic/submissions/${encodeURIComponent(pendingComplement.submission_id)}/complement-requests`, { cache: "no-store" }),
      fetch(`/sgi/api/academic/submissions/${encodeURIComponent(pendingComplement.submission_id)}/evidence`, { cache: "no-store" }),
    ]).then(async ([requestResponse, evidenceResponse]) => {
      const requestPayload: unknown = await requestResponse.json().catch(() => null);
      const evidencePayload: unknown = await evidenceResponse.json().catch(() => null);
      if (!requestResponse.ok || !evidenceResponse.ok) throw new Error("Não foi possível carregar a solicitação e os comprovantes anteriores.");
      if (!mounted) return;
      const requests = Array.isArray(requestPayload) ? requestPayload as ComplementRequest[] : [];
      setComplementRequest(requests.find((item) => !item.response_id) ?? null);
      setDetails((current) => ({
        ...current,
        [pendingComplement.submission_id]: {
          evidence: Array.isArray(evidencePayload) ? evidencePayload as Evidence[] : [],
          timeline: current[pendingComplement.submission_id]?.timeline ?? [],
          snapshots: current[pendingComplement.submission_id]?.snapshots ?? [],
        },
      }));
    }).catch((error: unknown) => { if (mounted) setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível carregar a solicitação." }); });
    return () => { mounted = false; };
  }, [pendingComplement?.submission_id]);

  function updateField(name: keyof typeof form, value: string) {
    setForm((current) => ({ ...current, [name]: value }));
  }

  async function parseJson(response: Response) {
    const payload: unknown = await response.json().catch(() => null);
    if (!response.ok) throw new Error(errorMessage(payload, "Não foi possível concluir a operação da Submissão."));
    return payload;
  }

  function formData() {
    return {
      activity_title: selectedActivity?.name ?? "",
      declared_hours: Number(form.declared_hours),
      realization_month: Number(form.realization_month),
      realization_year: Number(form.realization_year),
      reference_semester: form.reference_semester.trim(),
      institution: form.institution.trim(),
      proof_type: form.proof_type.trim(),
    };
  }

  function fieldRequested(name: string) {
    return pendingComplement ? complementRequest?.requested_form_fields.includes(name) ?? false : true;
  }

  function complementFormData() {
    const all = formData();
    if (!pendingComplement || !complementRequest) return all;
    return Object.fromEntries(complementRequest.requested_form_fields.map((field) => [field, all[field as keyof typeof all]]));
  }

  function validateForm() {
    if (pendingComplement) {
      if (!complementRequest) return "A solicitação de complemento ainda está sendo carregada.";
      if (unsupportedRequestedFields.length) return `Não é possível editar estes campos nesta tela: ${unsupportedRequestedFields.join(", ")}. Solicite ao Professor uma rodada com campos editáveis.`;
      for (const field of complementRequest.requested_form_fields) {
        const value = form[field as keyof typeof form];
        if (value == null || !String(value).trim()) return "Preencha os campos solicitados pelo Professor.";
      }
      if (complementRequest.request_evidence && !file) return "Anexe o novo comprovante solicitado.";
      if (complementRequest.request_observations && !observations.trim()) return "Preencha as observações adicionais solicitadas.";
      return null;
    }
    if (!selectedActivityId || !catalog?.version) return "Selecione uma AC com versão publicada.";
    if (!form.declared_hours || Number(form.declared_hours) <= 0) return "Informe a carga horária declarada.";
    if (!form.realization_month || Number(form.realization_month) < 1 || Number(form.realization_month) > 12) return "Informe o mês de realização entre 1 e 12.";
    if (!form.realization_year || Number(form.realization_year) < 1900) return "Informe o ano de realização.";
    if (!form.reference_semester.trim()) return "Informe o semestre de referência.";
    if (!form.institution.trim()) return "Informe a instituição ou projeto responsável.";
    if (!form.proof_type.trim()) return "Informe o tipo do comprovante.";
    if (!file && !editableSubmission) return "Anexe um comprovante digital.";
    return null;
  }

  async function validateFile(nextFile: File | null) {
    setFileError("");
    setFile(nextFile);
    if (!nextFile) return;
    if (nextFile.size > 2_000_000) { setFile(null); setFileError("O comprovante deve ter no máximo 2 MB."); return; }
    if (!isAllowedFile(nextFile)) { setFile(null); setFileError("Formato não permitido. Use PDF, JPG, JPEG ou PNG."); return; }
    if (!(await hasExpectedSignature(nextFile))) { setFile(null); setFileError("O conteúdo do arquivo não corresponde ao formato informado."); }
  }

  async function uploadEvidence(submissionId: string, nextFile: File) {
    const response = await fetch(`/sgi/api/academic/submissions/${encodeURIComponent(submissionId)}/evidence`, {
      method: "POST",
      headers: { "X-SGI-Filename": nextFile.name, "Content-Type": nextFile.type || "application/octet-stream" },
      body: await nextFile.arrayBuffer(),
    });
    return parseJson(response);
  }

  async function fileBase64(nextFile: File) {
    const bytes = new Uint8Array(await nextFile.arrayBuffer());
    let binary = "";
    for (const byte of bytes) binary += String.fromCharCode(byte);
    return btoa(binary);
  }

  async function submitSubmission(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const validation = validateForm();
    if (validation) { setFeedback({ kind: "error", message: validation }); return; }
    setBusy(true);
    setFeedback(null);
    try {
      let current = editableSubmission;
      if (current?.status === "NEEDS_INFORMATION") {
        if (!complementRequest) throw new Error("A solicitação de complemento ainda não foi carregada.");
        const response = await fetch(`/sgi/api/academic/submissions/${encodeURIComponent(current.submission_id)}/complement`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            request_id: complementRequest.request_id,
            form_data: complementFormData(),
            observations: complementRequest.request_observations ? observations.trim() : null,
            evidence: file ? {
              original_filename: file.name,
              content_type: file.type || "application/octet-stream",
              content_base64: await fileBase64(file),
            } : null,
          }),
        });
        current = await parseJson(response) as Submission;
      } else if (!current) {
        const response = await fetch("/sgi/api/academic/submissions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ activity_id: selectedActivityId, activity_version_id: catalog?.version?.activity_version_id, form_data: formData(), observations: observations.trim() || null }),
        });
        current = await parseJson(response) as Submission;
        setSubmissions((items) => [current as Submission, ...items]);
      } else if (current.status === "DRAFT") {
        const response = await fetch(`/sgi/api/academic/submissions/${encodeURIComponent(current.submission_id)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json", "If-Match": String(current.state_version) },
          body: JSON.stringify({ form_data: formData(), observations: observations.trim() || null }),
        });
        current = await parseJson(response) as Submission;
      }
      if (file && current && current.status === "DRAFT") await uploadEvidence(current.submission_id, file);
      if (current?.status === "DRAFT") {
        const response = await fetch(`/sgi/api/academic/submissions/${encodeURIComponent(current.submission_id)}/submit`, { method: "POST" });
        current = await parseJson(response) as Submission;
      }
      if (current) setSubmissions((items) => items.map((item) => item.submission_id === current?.submission_id ? current as Submission : item));
      setFile(null);
      setObservations("");
      setFeedback({ kind: "success", message: current?.status === "UNDER_REVIEW" ? "Complemento enviado na mesma Submissão para nova análise." : "Submissão enviada para análise." });
      window.dispatchEvent(new CustomEvent("sgi:certificate-submitted"));
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível concluir a Submissão." });
    } finally { setBusy(false); }
  }

  async function cancelSubmission(submissionId: string) {
    setBusy(true);
    try {
      const response = await fetch(`/sgi/api/academic/submissions/${encodeURIComponent(submissionId)}/cancel`, { method: "POST" });
      const updated = await parseJson(response) as Submission;
      setSubmissions((items) => items.map((item) => item.submission_id === submissionId ? updated : item));
      setFeedback({ kind: "success", message: "Submissão cancelada." });
    } catch (error) { setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível cancelar a Submissão." }); }
    finally { setBusy(false); }
  }

  async function loadDetails(submissionId: string) {
    try {
      const [evidenceResponse, timelineResponse, snapshotsResponse] = await Promise.all([
        fetch(`/sgi/api/academic/submissions/${encodeURIComponent(submissionId)}/evidence`, { cache: "no-store" }),
        fetch(`/sgi/api/academic/submissions/${encodeURIComponent(submissionId)}/timeline`, { cache: "no-store" }),
        fetch(`/sgi/api/academic/submissions/${encodeURIComponent(submissionId)}/snapshots`, { cache: "no-store" }),
      ]);
      const [evidence, timeline, snapshots] = await Promise.all([evidenceResponse.json(), timelineResponse.json(), snapshotsResponse.json()]);
      if (!evidenceResponse.ok || !timelineResponse.ok || !snapshotsResponse.ok) throw new Error("Não foi possível carregar o histórico completo da Submissão.");
      setDetails((current) => ({ ...current, [submissionId]: { evidence, timeline, snapshots } }));
    } catch (error) { setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível carregar o histórico." }); }
  }

  return (
    <section className="student-dashboard" aria-labelledby="student-submissions-title">
      <div>
        <p className="card-label">ACs, Atividades e Regras</p>
        <h2 id="student-submissions-title">Submissão acadêmica</h2>
        <p className="field-hint">A consulta e o envio usam a Grade atual do vínculo confirmado. A API permanece responsável por validar contexto, estado e arquivo.</p>
      </div>
      {loading ? <p className="form-feedback success" role="status">Carregando ACs aplicáveis e Submissões...</p> : null}
      {feedback ? <p className={`form-feedback ${feedback.kind}`} role={feedback.kind === "error" ? "alert" : "status"}>{feedback.message}</p> : null}
      {!loading && !canCreate ? <p className="form-feedback warning" role="status">A Submissão acadêmica só pode ser iniciada após o vínculo estar CONFIRMED. Estado atual: {binding ? binding.status : "vínculo não cadastrado"}.</p> : null}
      {canCreate || pendingComplement ? (
        <>
          {editableSubmissions.length > 1 ? <div className="form-field"><label className="field-label" htmlFor="editable-submission">Submissão em edição</label><select id="editable-submission" value={selectedEditableSubmissionId ?? ""} onChange={(event) => setSelectedEditableSubmissionId(event.target.value || null)}><option value="">Selecione uma Submissão</option>{editableSubmissions.map((item) => <option key={item.submission_id} value={item.submission_id}>{item.submission_id} · {statusLabels[item.status]} · {item.activity_id}</option>)}</select><p className="field-hint">Escolha explicitamente qual rascunho ou pendência será operado.</p></div> : null}
          {canCreate && !pendingComplement ? <div className="dashboard-context" aria-label="Catálogo aplicável ao aluno">
            <p>O catálogo abaixo é filtrado pelo Curso e pela Grade atual confirmados.</p>
            <div className="form-field">
              <label className="field-label" htmlFor="submission-activity">AC / Atividade</label>
              <select id="submission-activity" value={selectedActivityId} onChange={(event) => setSelectedActivityId(event.target.value)}>
                <option value="">Selecione uma atividade publicada</option>
                {activities.map((activity) => <option key={activity.activity_id} value={activity.activity_id}>{activity.name} · {activity.required_hours}h</option>)}
              </select>
            </div>
            {selectedActivity ? <p className="field-hint">{selectedActivity.description ?? "Sem descrição informada pelo catálogo."}</p> : null}
            {catalog ? <div className="form-feedback success" role="status">Versão aplicável: {catalog.version ? `v${catalog.version.version_number} · checksum ${catalog.version.checksum}` : "não publicada"}<ul className="notice-list">{[...catalog.global_rules, ...catalog.items.flatMap((item) => item.rules)].map((rule, index) => <li key={`${rule.rule_kind}-${index}`}>{rule.rule_kind}: {JSON.stringify(rule.rule_content)}</li>)}</ul></div> : null}
          </div> : null}
          {pendingComplement && complementRequest ? <div className="form-feedback warning" role="status"><strong>Complementação solicitada pelo Professor</strong><p>{complementRequest.instruction}</p><p>Você deve alterar somente: {complementRequest.requested_form_fields.length ? complementRequest.requested_form_fields.map((field) => formFieldLabels[field] ?? field).join(", ") : "nenhum campo do formulário"}{complementRequest.request_evidence ? "; enviar um novo comprovante" : ""}{complementRequest.request_observations ? "; informar observações adicionais" : ""}.</p>{unsupportedRequestedFields.length ? <p>Campos não editáveis preservados no histórico: {unsupportedRequestedFields.join(", ")}.</p> : null}{details[pendingComplement.submission_id]?.evidence.length ? <p>Comprovantes anteriores preservados: {details[pendingComplement.submission_id].evidence.map((item) => item.original_filename).join(", ")}.</p> : null}</div> : null}
          {!editableSubmission && editableSubmissions.length > 1 ? <p className="form-feedback warning" role="status">Selecione uma Submissão para continuar.</p> : null}
          {editableSubmissions.length <= 1 || editableSubmission ? <form className="registration-form" onSubmit={submitSubmission} noValidate>
            <p className="card-label">Formulário estruturado</p>
            <div className="form-field"><label className="field-label" htmlFor="submission-declared-hours">Carga horária declarada</label><input id="submission-declared-hours" type="number" min="1" value={form.declared_hours} onChange={(event) => updateField("declared_hours", event.target.value)} aria-describedby="submission-hours-hint" disabled={!fieldRequested("declared_hours")} required={!pendingComplement || fieldRequested("declared_hours")} /><p className="field-hint" id="submission-hours-hint">A decisão de horas reconhecidas pertence ao Professor Validador.</p></div>
            <div className="form-field"><label className="field-label" htmlFor="submission-realization-month">Mês de realização</label><input id="submission-realization-month" type="number" min="1" max="12" value={form.realization_month} onChange={(event) => updateField("realization_month", event.target.value)} disabled={!fieldRequested("realization_month")} required={!pendingComplement || fieldRequested("realization_month")} /></div>
            <div className="form-field"><label className="field-label" htmlFor="submission-realization-year">Ano de realização</label><input id="submission-realization-year" type="number" min="1900" value={form.realization_year} onChange={(event) => updateField("realization_year", event.target.value)} disabled={!fieldRequested("realization_year")} required={!pendingComplement || fieldRequested("realization_year")} /></div>
            <div className="form-field"><label className="field-label" htmlFor="submission-reference-semester">Semestre de referência</label><input id="submission-reference-semester" value={form.reference_semester} onChange={(event) => updateField("reference_semester", event.target.value)} aria-describedby="submission-semester-hint" disabled={!fieldRequested("reference_semester")} required={!pendingComplement || fieldRequested("reference_semester")} /><p className="field-hint" id="submission-semester-hint">Informe o valor conforme o contrato institucional já retornado pelo backend.</p></div>
            <div className="form-field"><label className="field-label" htmlFor="submission-institution">Instituição ou projeto responsável</label><input id="submission-institution" value={form.institution} onChange={(event) => updateField("institution", event.target.value)} disabled={!fieldRequested("institution")} required={!pendingComplement || fieldRequested("institution")} /></div>
            <div className="form-field"><label className="field-label" htmlFor="submission-proof-type">Tipo do comprovante</label><input id="submission-proof-type" value={form.proof_type} onChange={(event) => updateField("proof_type", event.target.value)} disabled={!fieldRequested("proof_type")} required={!pendingComplement || fieldRequested("proof_type")} /></div>
            <div className="form-field"><label className="field-label" htmlFor="submission-observations">Observações {pendingComplement && complementRequest?.request_observations ? <span className="field-hint">(solicitadas)</span> : <span className="field-hint">(opcional)</span>}</label>{pendingComplement && pendingComplement.observations ? <p className="field-hint">Observações anteriores preservadas: {pendingComplement.observations}</p> : null}<textarea id="submission-observations" value={observations} onChange={(event) => setObservations(event.target.value)} maxLength={4000} disabled={Boolean(pendingComplement && !complementRequest?.request_observations)} /></div>
            <div className="form-field"><label className="field-label" htmlFor="submission-evidence">{pendingComplement ? "Novo comprovante solicitado" : "Comprovante digital"}</label><input id="submission-evidence" type="file" accept=".pdf,.jpg,.jpeg,.png" onChange={(event: ChangeEvent<HTMLInputElement>) => void validateFile(event.target.files?.[0] ?? null)} aria-describedby="submission-file-help" disabled={Boolean(pendingComplement && !complementRequest?.request_evidence)} /><p className="field-hint" id="submission-file-help">PDF, JPG, JPEG ou PNG, até 2 MB. {pendingComplement ? "O arquivo será enviado junto com a resposta, preservando o comprovante anterior." : "O envio é mediado pelo BFF e validado novamente pelo backend."}</p>{file ? <p className="field-hint">Arquivo selecionado: {file.name}</p> : null}{fileError ? <p className="form-feedback error" role="alert">{fileError}</p> : null}</div>
            <button type="submit" disabled={busy || (!pendingComplement && !catalog?.version)}>{busy ? "Enviando..." : editableSubmission?.status === "NEEDS_INFORMATION" ? "Enviar complemento" : "Criar e enviar Submissão"}</button>
          </form> : null}
          <div className="dashboard-context" aria-label="Submissões anteriores">
            <h3>Histórico e decisões</h3>
            <p className="field-hint">Cada Submissão possui seu próprio contexto, snapshot e decisão. Após migração, uma nova Submissão não transporta horas reconhecidas anteriores.</p>
            {!submissions.length ? <p role="status">Nenhuma Submissão registrada neste vínculo.</p> : null}
            <ul className="certificate-history-list">
              {submissions.map((submission) => <li key={submission.submission_id} className="certificate-history-item"><h4>{selectedActivityId === submission.activity_id ? selectedActivity?.name ?? submission.activity_id : submission.activity_id}</h4><p>Estado: {statusLabels[submission.status]} · Grade do contexto: {submission.grade_id} · Horas reconhecidas: {submission.recognized_hours}</p><p>Observações: {submission.observations || "Não preenchidas."}</p><p>Enviada em: {formatDate(submission.submitted_at)} · Decidida em: {formatDate(submission.decided_at)}</p><div className="certificate-history-actions"><button type="button" className="secondary-action" onClick={() => void loadDetails(submission.submission_id)}>Consultar histórico e snapshots</button>{submission.status === "DRAFT" || submission.status === "SUBMITTED" || submission.status === "UNDER_REVIEW" || submission.status === "NEEDS_INFORMATION" ? <button type="button" className="secondary-action" onClick={() => void cancelSubmission(submission.submission_id)} disabled={busy}>Cancelar Submissão</button> : null}</div>{details[submission.submission_id] ? <div className="dashboard-context"><p>Comprovantes: {details[submission.submission_id].evidence.map((item) => `${item.original_filename} (${item.size_bytes} bytes)`).join(", ") || "Nenhum"}</p><h5>Eventos</h5><ol>{details[submission.submission_id].timeline.map((item) => <li key={item.event_id}>{item.new_status} · {formatDate(item.occurred_at)}{item.reason ? ` — ${item.reason}` : ""}</li>)}</ol><h5>Decisões imutáveis</h5><ol>{details[submission.submission_id].snapshots.map((item) => <li key={item.snapshot_id}>{item.outcome} · {item.recognized_hours}h · {formatDate(item.decided_at)}</li>)}</ol></div> : null}</li>)}
            </ul>
          </div>
        </>
      ) : null}
    </section>
  );
}
