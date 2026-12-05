"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";

type BindingStatus = "PENDING_CONFIRMATION" | "CONFIRMED" | "REJECTED";
type DerivationStatus = "PARTIAL" | "INDETERMINATE";
type MigrationState = "REQUESTED" | "NEEDS_INFORMATION" | "APPROVED" | "REJECTED" | "CANCELLED";

type Binding = {
  binding_id: string;
  enrollment_raw: string;
  status: BindingStatus;
  derivation_status: DerivationStatus;
  derivation_rule: string;
  derived_data: Record<string, unknown>;
  course_id: string | null;
  initial_grade_id: string | null;
  current_grade_id: string | null;
  rejection_reason: string | null;
  state_version: number;
};

type Migration = {
  request_id: string;
  source_grade_id: string;
  target_grade_id: string;
  state: MigrationState;
  justification: string;
  student_complement: string | null;
  decision_justification: string | null;
};

type Course = {
  course_id: string;
  name: string;
  grades: Array<{ grade_id: string; name: string; active: boolean }>;
};
type MigrationDestination = { grade_id: string; name: string };

const bindingLabels: Record<BindingStatus, string> = {
  PENDING_CONFIRMATION: "Aguardando confirmação do Professor Validador",
  CONFIRMED: "Vínculo confirmado",
  REJECTED: "Vínculo rejeitado",
};

const migrationLabels: Record<MigrationState, string> = {
  REQUESTED: "Solicitada",
  NEEDS_INFORMATION: "Aguardando complemento do aluno",
  APPROVED: "Aprovada",
  REJECTED: "Rejeitada",
  CANCELLED: "Cancelada",
};

function errorMessage(payload: unknown, fallback: string) {
  if (typeof payload === "object" && payload !== null && "detail" in payload) {
    const detail = payload.detail;
    if (typeof detail === "string") return detail;
    if (typeof detail === "object" && detail !== null && "message" in detail && typeof detail.message === "string") {
      return detail.message;
    }
  }
  return fallback;
}

function gradeName(courses: Course[], gradeId: string | null) {
  if (!gradeId) return "Não determinado pelo backend";
  return courses.flatMap((course) => course.grades).find((grade) => grade.grade_id === gradeId)?.name ?? gradeId;
}

function derivedValue(value: unknown) {
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (typeof value === "boolean") return value ? "sim" : "não";
  return null;
}

export function StudentBindingPanel() {
  const [binding, setBinding] = useState<Binding | null>(null);
  const [courses, setCourses] = useState<Course[]>([]);
  const [eligibleDestinations, setEligibleDestinations] = useState<MigrationDestination[]>([]);
  const [eligibleDestinationsUnavailable, setEligibleDestinationsUnavailable] = useState(false);
  const [enrollment, setEnrollment] = useState("");
  const [migration, setMigration] = useState<Migration | null>(null);
  const [migrations, setMigrations] = useState<Migration[]>([]);
  const [targetGradeId, setTargetGradeId] = useState("");
  const [justification, setJustification] = useState("");
  const [complement, setComplement] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ kind: "error" | "success"; message: string } | null>(null);

  const targetGrades = useMemo(
    () => eligibleDestinations.filter((grade) => grade.grade_id !== binding?.current_grade_id),
    [binding?.current_grade_id, eligibleDestinations],
  );

  async function load() {
    setLoading(true);
    setFeedback(null);
    setEligibleDestinationsUnavailable(false);
    try {
      const [bindingResponse, coursesResponse, migrationsResponse] = await Promise.all([
        fetch("/sgi/api/academic/binding", { cache: "no-store" }),
        fetch("/sgi/api/academic/courses", { cache: "no-store" }),
        fetch("/sgi/api/academic/migrations", { cache: "no-store" }),
      ]);
      const bindingPayload: unknown = await bindingResponse.json().catch(() => null);
      const coursesPayload: unknown = await coursesResponse.json().catch(() => null);
      const migrationsPayload: unknown = await migrationsResponse.json().catch(() => null);
      const eligibleResponse = await fetch("/sgi/api/academic/migrations/eligible-destinations", { cache: "no-store" });
      const eligiblePayload: unknown = await eligibleResponse.json().catch(() => null);
      if (bindingResponse.status === 404) {
        setBinding(null);
      } else if (!bindingResponse.ok) {
        throw new Error(errorMessage(bindingPayload, "Não foi possível carregar o vínculo acadêmico."));
      } else {
        setBinding(bindingPayload as Binding);
        setEnrollment((bindingPayload as Binding).enrollment_raw);
      }
      if (coursesResponse.ok && Array.isArray(coursesPayload)) setCourses(coursesPayload as Course[]);
      if (!migrationsResponse.ok) throw new Error(errorMessage(migrationsPayload, "Não foi possível carregar suas solicitações de migração."));
      const ownMigrations = Array.isArray(migrationsPayload) ? migrationsPayload as Migration[] : [];
      setMigrations(ownMigrations);
      if (!eligibleResponse.ok) {
        setEligibleDestinationsUnavailable(true);
        throw new Error(errorMessage(eligiblePayload, "Não foi possível consultar as Grades destino elegíveis."));
      }
      setEligibleDestinations(Array.isArray(eligiblePayload) ? eligiblePayload as MigrationDestination[] : []);
      const storedMigrationId = window.localStorage.getItem("sgi:student-migration-request-id");
      setMigration(ownMigrations.find((item) => item.request_id === storedMigrationId) ?? ownMigrations.at(-1) ?? null);
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível carregar o vínculo acadêmico." });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function sendJson(path: string, method: "POST", body?: object) {
    const response = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    const payload: unknown = await response.json().catch(() => null);
    if (!response.ok) throw new Error(errorMessage(payload, "Não foi possível concluir a operação."));
    return payload;
  }

  async function submitEnrollment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!enrollment.trim()) {
      setFeedback({ kind: "error", message: "Informe a matrícula." });
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const payload = await sendJson("/sgi/api/academic/binding", "POST", { enrollment: enrollment.trim() });
      setBinding(payload as Binding);
      setFeedback({ kind: "success", message: "Matrícula registrada. O vínculo aguarda análise do Professor Validador." });
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível registrar a matrícula." });
    } finally {
      setBusy(false);
    }
  }

  async function requestMigration(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!targetGradeId || !justification.trim()) {
      setFeedback({ kind: "error", message: "Informe a Grade destino e a justificativa da migração." });
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const payload = await sendJson("/sgi/api/academic/migrations", "POST", {
        target_grade_id: targetGradeId,
        justification: justification.trim(),
      });
      setMigration(payload as Migration);
      setMigrations((current) => [payload as Migration, ...current]);
      window.localStorage.setItem("sgi:student-migration-request-id", (payload as Migration).request_id);
      setJustification("");
      setFeedback({ kind: "success", message: "Solicitação de migração registrada para análise do Professor Validador." });
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível solicitar a migração." });
    } finally {
      setBusy(false);
    }
  }

  async function complementMigration(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!migration || !complement.trim()) {
      setFeedback({ kind: "error", message: "Informe o complemento solicitado." });
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const payload = await sendJson(`/sgi/api/academic/migrations/${encodeURIComponent(migration.request_id)}/complement`, "POST", { complement: complement.trim() });
      setMigration(payload as Migration);
      setMigrations((current) => current.map((item) => item.request_id === (payload as Migration).request_id ? payload as Migration : item));
      setComplement("");
      setFeedback({ kind: "success", message: "Complemento anexado à mesma solicitação de migração." });
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível complementar a migração." });
    } finally {
      setBusy(false);
    }
  }

  async function cancelMigration() {
    if (!migration) return;
    setBusy(true);
    setFeedback(null);
    try {
      const payload = await sendJson(`/sgi/api/academic/migrations/${encodeURIComponent(migration.request_id)}/cancel`, "POST");
      setMigration(payload as Migration);
      setMigrations((current) => current.map((item) => item.request_id === (payload as Migration).request_id ? payload as Migration : item));
      setFeedback({ kind: "success", message: "Solicitação de migração cancelada." });
    } catch (error) {
      setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível cancelar a migração." });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="registration-panel" aria-labelledby="student-binding-title">
      <article className="process-orientation">
        <p className="card-label">Vínculo acadêmico</p>
        <h2 id="student-binding-title">Informe sua matrícula</h2>
        <p>
          O SGI interpreta somente o que estiver sustentado pelos dados institucionais e encaminha o vínculo para confirmação do Professor Validador.
        </p>
        {loading ? <p className="form-feedback success" role="status">Carregando vínculo acadêmico...</p> : null}
        {feedback ? <p className={`form-feedback ${feedback.kind}`} role={feedback.kind === "error" ? "alert" : "status"}>{feedback.message}</p> : null}
      </article>

      {!binding ? (
        <form className="registration-form" onSubmit={submitEnrollment} noValidate>
          <div className="form-field">
            <label className="field-label" htmlFor="student-enrollment">Matrícula</label>
            <input id="student-enrollment" value={enrollment} onChange={(event) => setEnrollment(event.target.value)} minLength={3} maxLength={32} autoComplete="off" required />
            <p className="field-hint">Curso, Grade, ano, período e dígito não são escolhidos nesta etapa.</p>
          </div>
          <button type="submit" disabled={loading || busy}>{busy ? "Registrando..." : "Registrar matrícula"}</button>
        </form>
      ) : (
        <article className="notice-card" aria-label="Estado do vínculo acadêmico">
          <p className="card-label">Estado do vínculo</p>
          <h2>{bindingLabels[binding.status]}</h2>
          <dl className="dashboard-context">
            <div><dt>Matrícula informada</dt><dd>{binding.enrollment_raw}</dd></div>
            <div><dt>Interpretação</dt><dd>{binding.derivation_status === "PARTIAL" ? "Parcial" : "Indeterminada"}</dd></div>
          </dl>
          {binding.derivation_status === "PARTIAL" ? (
            <div className="form-feedback warning" role="status">
              <strong>Interpretação parcial.</strong> O sistema não completa dados ausentes por conta própria.
              <ul className="notice-list">
                {Object.entries(binding.derived_data).map(([key, value]) => {
                  const readable = derivedValue(value);
                  return readable ? <li key={key}>{key}: {readable}</li> : null;
                })}
              </ul>
            </div>
          ) : (
            <p className="form-feedback warning" role="status">Interpretação indeterminada. A matrícula bruta foi preservada e nenhum Curso, Grade, ano, período ou dígito foi inferido.</p>
          )}
          {binding.status === "PENDING_CONFIRMATION" ? <p className="field-hint">A confirmação é exclusiva do Professor Validador delegado. Você não pode confirmar o próprio vínculo.</p> : null}
          {binding.status === "REJECTED" ? <p className="form-feedback error" role="status">Motivo informado: {binding.rejection_reason ?? "Não informado pelo backend."}</p> : null}
          {binding.status === "CONFIRMED" ? (
            <>
              <dl className="dashboard-context">
                <div><dt>Curso</dt><dd>{binding.course_id ?? "Não determinado pelo backend"}</dd></div>
                <div><dt>Grade inicial (histórica)</dt><dd>{gradeName(courses, binding.initial_grade_id)}</dd></div>
                <div><dt>Grade atual</dt><dd>{gradeName(courses, binding.current_grade_id)}</dd></div>
              </dl>
              <p className="field-hint">A Grade inicial permanece histórica. A Grade atual só muda após aprovação de uma migração individual pelo Professor Validador.</p>
            </>
          ) : null}
          <button type="button" className="secondary-action" onClick={() => void load()} disabled={busy}>Atualizar estado</button>
        </article>
      )}

      {binding?.status === "CONFIRMED" && !migration ? (
        <form className="registration-form" onSubmit={requestMigration} aria-labelledby="migration-request-title">
          <p className="card-label">Migração curricular individual</p>
          <h2 id="migration-request-title">Solicitar mudança de Grade atual</h2>
          <p className="field-hint">A solicitação será analisada pelo Professor Validador. A Grade inicial não será alterada.</p>
          <div className="form-field">
            <label className="field-label" htmlFor="migration-target-grade">Grade destino disponível para migração</label>
            <select id="migration-target-grade" value={targetGradeId} onChange={(event) => setTargetGradeId(event.target.value)} required>
              <option value="">Selecione uma Grade destino</option>
              {targetGrades.map((grade) => <option key={grade.grade_id} value={grade.grade_id}>{grade.name}</option>)}
            </select>
          </div>
          <div className="form-field">
            <label className="field-label" htmlFor="migration-justification">Justificativa</label>
            <textarea id="migration-justification" value={justification} onChange={(event) => setJustification(event.target.value)} maxLength={2000} required />
          </div>
          <button type="submit" disabled={busy || !targetGrades.length}>{busy ? "Enviando..." : "Solicitar migração"}</button>
          {!targetGrades.length && !eligibleDestinationsUnavailable ? <p className="field-hint">Não existe uma nova grade disponível para migração neste momento.</p> : null}
        </form>
      ) : null}

      {migration ? (
        <article className="notice-card" aria-labelledby="migration-state-title">
          <p className="card-label">Solicitação de migração</p>
          {migrations.length > 1 ? (
            <label className="form-field" htmlFor="existing-migration-request">
              <span className="field-label">Solicitações anteriores</span>
              <select id="existing-migration-request" value={migration.request_id} onChange={(event) => setMigration(migrations.find((item) => item.request_id === event.target.value) ?? null)} disabled={busy}>
                {migrations.map((item) => <option key={item.request_id} value={item.request_id}>{migrationLabels[item.state]} · {item.request_id}</option>)}
              </select>
            </label>
          ) : null}
          <h2 id="migration-state-title">{migrationLabels[migration.state]}</h2>
          <dl className="dashboard-context">
            <div><dt>Grade de origem</dt><dd>{gradeName(courses, migration.source_grade_id)}</dd></div>
            <div><dt>Grade destino</dt><dd>{gradeName(courses, migration.target_grade_id)}</dd></div>
          </dl>
          <p>{migration.justification}</p>
          {migration.decision_justification ? <p className="field-hint">Retorno do Professor Validador: {migration.decision_justification}</p> : null}
          {migration.state === "NEEDS_INFORMATION" ? (
            <form className="form-field" onSubmit={complementMigration}>
              <label className="field-label" htmlFor="migration-complement">Complemento solicitado</label>
              <textarea id="migration-complement" value={complement} onChange={(event) => setComplement(event.target.value)} maxLength={2000} required />
              <button type="submit" disabled={busy}>{busy ? "Enviando..." : "Enviar complemento na mesma solicitação"}</button>
            </form>
          ) : null}
          {migration.state === "REQUESTED" || migration.state === "NEEDS_INFORMATION" ? <button type="button" className="secondary-action" onClick={() => void cancelMigration()} disabled={busy}>Cancelar solicitação</button> : null}
          {migration.state === "APPROVED" ? <><p className="form-feedback success" role="status">A aprovação persistida altera somente a Grade atual. Horas e decisões de Submissões anteriores não são transportadas.</p><button type="button" className="secondary-action" onClick={() => void load()} disabled={busy}>Atualizar vínculo e Grade atual</button></> : null}
        </article>
      ) : null}
    </section>
  );
}
