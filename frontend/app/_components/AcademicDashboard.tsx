"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

import { createIdempotencyKey } from "./idempotencyKey";
import { withSgiBasePath } from "./sgiPath";

type DashboardMode = "VALIDATOR" | "ADMIN";
type DashboardCapabilities = {
  can_view_dashboards: boolean;
  can_reprocess: boolean;
};
type Metric = {
  key: string;
  label: string;
  unit: "HOURS" | "CERTIFICATES" | "STUDENTS";
  value: number | string | null;
  state: string;
  drill_down?: { kind: string; href: string } | null;
};
type Limitation = { code: string; message: string };
type DashboardEnvelope = {
  dashboard_type: DashboardMode;
  reference_at: string;
  generated_at: string;
  query_definition: { scope_type: string; course_ids: string[] };
  rule_context: { status: string; versions: Array<{ version_id: string; checksum: string }> };
  metrics: Metric[];
  breakdowns: unknown[];
  limitations: Limitation[];
  correlation_id: string;
};
type Task = {
  task_id: string;
  status: string;
  failure_code?: string | null;
  progress?: { current: number; total?: number | null; unit: string } | null;
  cancellable?: boolean;
  reprocessable?: boolean;
  failure?: { code: string; message: string; correlation_id: string } | null;
  reason?: { code: string; message: string } | null;
};

const terminalStates = new Set(["SUCCEEDED", "FAILED", "FAILED_FINAL", "CANCELLED", "EXPIRED"]);

function isDashboardCapabilities(value: unknown): value is DashboardCapabilities {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const candidate = value as Partial<DashboardCapabilities>;
  return typeof candidate.can_view_dashboards === "boolean"
    && typeof candidate.can_reprocess === "boolean";
}

function errorMessage(payload: unknown): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail?: unknown }).detail;
    if (detail && typeof detail === "object" && "message" in detail) {
      return String((detail as { message: unknown }).message);
    }
    if (typeof detail === "string") return detail;
  }
  return "Não foi possível carregar o dashboard acadêmico.";
}

function metricValue(metric: Metric): string {
  if (metric.value === null || metric.state !== "COMPLETE") return "Inconclusivo";
  return metric.unit === "HOURS" ? `${metric.value} h` : String(metric.value);
}

export function AcademicDashboard({
  mode,
  courseSource,
}: {
  mode: DashboardMode;
  courseSource: string;
}) {
  const endpoint = mode === "VALIDATOR" ? "/sgi/api/academic/validator-dashboard" : "/sgi/api/academic/admin-dashboard";
  const [courses, setCourses] = useState<Array<{ course_id: string; code: string; name: string; active?: boolean }>>([]);
  const [draft, setDraft] = useState({ course_id: "", reference_semester: "", grade_id: "", rule_version_id: "" });
  const [filters, setFilters] = useState(draft);
  const [payload, setPayload] = useState<DashboardEnvelope | null>(null);
  const [task, setTask] = useState<Task | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [capabilities, setCapabilities] = useState<DashboardCapabilities | null>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  const resultRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let active = true;
    fetch("/sgi/api/academic/reports/capabilities", { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json().catch(() => null);
        if (!response.ok || !isDashboardCapabilities(body)) throw new Error("Autorização de dashboard indisponível.");
        return body;
      })
      .then((body) => { if (active) setCapabilities(body); })
      .catch(() => { if (active) setCapabilities({ can_view_dashboards: false, can_reprocess: false }); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (capabilities?.can_view_dashboards !== true) return;
    fetch(courseSource, { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json().catch(() => null);
        if (!response.ok) throw new Error(errorMessage(body));
        return Array.isArray(body) ? body : [];
      })
      .then((items) => setCourses(items.filter((item) => item.active !== false)))
      .catch(() => setCourses([]));
  }, [capabilities?.can_view_dashboards, courseSource]);

  useEffect(() => {
    if (capabilities?.can_view_dashboards !== true) {
      setLoading(false);
      return;
    }
    let active = true;
    const params = new URLSearchParams();
    Object.entries(filters).forEach(([key, value]) => { if (value) params.set(key, value); });
    setLoading(true);
    setError(null);
    setTask(null);
    fetch(`${endpoint}?${params.toString()}`, {
      headers: { "idempotency-key": createIdempotencyKey() },
      cache: "no-store",
    })
      .then(async (response) => {
        const body = await response.json().catch(() => null);
        if (!response.ok) throw new Error(errorMessage(body));
        return { status: response.status, body };
      })
      .then(({ body }) => {
        if (!active) return;
        if (body?.task) setTask(body.task as Task);
        else setPayload(body as DashboardEnvelope);
      })
      .catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : "Não foi possível carregar o dashboard acadêmico.");
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [capabilities?.can_view_dashboards, endpoint, filters, reload]);

  useEffect(() => {
    if (!task || terminalStates.has(task.status)) return;
    const timer = window.setTimeout(() => {
      fetch(`/sgi/api/operational/tasks/${encodeURIComponent(task.task_id)}`, { cache: "no-store" })
        .then(async (response) => {
          const body = await response.json().catch(() => null);
          if (!response.ok) {
            if ([401, 403, 404].includes(response.status)) {
              setTask(null);
              setCapabilities((current) => current ? { ...current, can_view_dashboards: false, can_reprocess: false } : current);
            }
            throw new Error(errorMessage(body));
          }
          setTask(body as Task);
        })
        .catch((cause: unknown) => setError(cause instanceof Error ? cause.message : "Falha ao acompanhar o processamento."));
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [task]);

  useEffect(() => {
    if (task?.status !== "SUCCEEDED") return;
    setLoading(true);
    fetch(`/sgi/api/academic/reports/jobs/${encodeURIComponent(task.task_id)}/result`, { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json().catch(() => null);
        if (!response.ok) {
          if ([401, 403, 404].includes(response.status)) {
            setTask(null);
            setCapabilities((current) => current ? { ...current, can_view_dashboards: false, can_reprocess: false } : current);
          }
          throw new Error(errorMessage(body));
        }
        return body as DashboardEnvelope;
      })
      .then((body) => { setPayload(body); setError(null); })
      .catch((cause: unknown) => setError(cause instanceof Error ? cause.message : "Falha ao recuperar o dashboard processado."))
      .finally(() => setLoading(false));
  }, [task?.status, task?.task_id]);

  useEffect(() => { if (error) retryRef.current?.focus(); }, [error]);
  useEffect(() => { if (payload) resultRef.current?.focus(); }, [payload]);

  function apply(event: FormEvent) {
    event.preventDefault();
    setPayload(null);
    setFilters(draft);
  }

  async function taskAction(action: "cancel" | "reprocess") {
    if (!task) return;
    if (action === "reprocess" && capabilities?.can_reprocess !== true) return;
    setLoading(true);
    setError(null);
    try {
      const response = await fetch(
        `/sgi/api/operational/tasks/${encodeURIComponent(task.task_id)}/${action}`,
        { method: "POST" },
      );
      const body = await response.json().catch(() => null);
      if (!response.ok) throw new Error(errorMessage(body));
      if (body?.task) {
        setTask(body.task as Task);
      } else {
        const refreshed = await fetch(
          `/sgi/api/operational/tasks/${encodeURIComponent(task.task_id)}`,
          { cache: "no-store" },
        );
        const refreshedBody = await refreshed.json().catch(() => null);
        if (!refreshed.ok) throw new Error(errorMessage(refreshedBody));
        setTask(refreshedBody as Task);
      }
      setPayload(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "A ação sobre a tarefa falhou.");
    } finally {
      setLoading(false);
    }
  }

  const failedTask = task && terminalStates.has(task.status) && task.status !== "SUCCEEDED";
  const emptyResult = Boolean(
    payload
    && payload.breakdowns.length === 0
    && payload.metrics.length > 0
    && payload.metrics.every((metric) => metric.state === "COMPLETE" && metric.value === 0),
  );
  if (capabilities === null) {
    return <section className="registration-form" aria-labelledby={`${mode.toLowerCase()}-dashboard-title`}>
      <p className="card-label">Dashboard acadêmico</p>
      <h2 id={`${mode.toLowerCase()}-dashboard-title`}>{mode === "VALIDATOR" ? "Visão consolidada do validador" : "Visão consolidada administrativa"}</h2>
      <p role="status">Verificando autorização efetiva...</p>
    </section>;
  }

  if (!capabilities.can_view_dashboards) {
    return <section className="registration-form" aria-labelledby={`${mode.toLowerCase()}-dashboard-title`}>
      <p className="card-label">Dashboard acadêmico</p>
      <h2 id={`${mode.toLowerCase()}-dashboard-title`}>{mode === "VALIDATOR" ? "Visão consolidada do validador" : "Visão consolidada administrativa"}</h2>
      <p role="status">Dashboard indisponível para a autorização efetiva desta sessão.</p>
    </section>;
  }

  return (
    <section className="registration-form" aria-labelledby={`${mode.toLowerCase()}-dashboard-title`}>
      <p className="card-label">Dashboard acadêmico</p>
      <h2 id={`${mode.toLowerCase()}-dashboard-title`}>
        {mode === "VALIDATOR" ? "Visão consolidada do validador" : "Visão consolidada administrativa"}
      </h2>
      <form onSubmit={apply} aria-label="Filtros do dashboard acadêmico">
        <label htmlFor={`${mode}-dashboard-course`}>Curso</label>
        <select id={`${mode}-dashboard-course`} value={draft.course_id} onChange={(event) => setDraft({ ...draft, course_id: event.target.value })}>
          <option value="">Todos os cursos autorizados</option>
          {courses.map((course) => <option key={course.course_id} value={course.course_id}>{course.code} — {course.name}</option>)}
        </select>
        <label htmlFor={`${mode}-dashboard-semester`}>Semestre de referência (opcional)</label>
        <input id={`${mode}-dashboard-semester`} placeholder="2026.1" maxLength={6} value={draft.reference_semester} onChange={(event) => setDraft({ ...draft, reference_semester: event.target.value })} />
        <label htmlFor={`${mode}-dashboard-grade`}>Grade curricular (opcional)</label>
        <input id={`${mode}-dashboard-grade`} maxLength={80} value={draft.grade_id} onChange={(event) => setDraft({ ...draft, grade_id: event.target.value })} />
        <label htmlFor={`${mode}-dashboard-rule`}>Versão de regra (opcional)</label>
        <input id={`${mode}-dashboard-rule`} maxLength={80} value={draft.rule_version_id} onChange={(event) => setDraft({ ...draft, rule_version_id: event.target.value })} />
        <button type="submit" disabled={loading}>Aplicar filtros</button>
      </form>

      {loading ? <p role="status">Carregando dashboard...</p> : null}
      {task && task.status !== "SUCCEEDED" && !failedTask ? (
        <div role="status" className="form-feedback success">
          <p>Consolidação multicurso em processamento: {task.status}.</p>
          {task.progress ? <p>{task.progress.current}{task.progress.total ? ` de ${task.progress.total}` : ""} {task.progress.unit}</p> : null}
          {task.cancellable ? <button type="button" onClick={() => void taskAction("cancel")}>Cancelar processamento</button> : null}
        </div>
      ) : null}
      {failedTask ? <div role="alert" className="form-feedback error"><p>{task.failure?.message ?? task.reason?.message ?? `A consolidação terminou sem resultado (${task.status}${task.failure_code ? ` — ${task.failure_code}` : ""}).`}</p>{task.reprocessable && capabilities.can_reprocess ? <button type="button" onClick={() => void taskAction("reprocess")}>Reprocessar</button> : null}</div> : null}
      {error ? <div role="alert" className="form-feedback error"><p>{error}</p><button ref={retryRef} type="button" onClick={() => setReload((value) => value + 1)}>Tentar novamente</button></div> : null}

      {!loading && !error && payload ? <div ref={resultRef} tabIndex={-1}>
        <p className="field-hint">Referência: {payload.reference_at} · Escopo: {payload.query_definition.scope_type} ({payload.query_definition.course_ids.length} curso(s)).</p>
        {emptyResult ? <p role="status">Nenhum registro encontrado para o recorte informado.</p> : null}
        <div className="dashboard-totals" aria-label="Métricas do dashboard">
          {payload.metrics.map((metric) => <article className="dashboard-total-card" key={metric.key}><h3>{metric.label}</h3><p>{metricValue(metric)}</p>{metric.drill_down ? <a href={withSgiBasePath(metric.drill_down.href)}>Ver detalhes de {metric.label.toLocaleLowerCase("pt-BR")}</a> : null}</article>)}
        </div>
        {payload.limitations.length ? <div className="form-feedback warning" role="status"><h3>Limitações do recorte</h3><ul>{payload.limitations.map((item) => <li key={`${item.code}-${item.message}`}>{item.message}</li>)}</ul></div> : null}
        <p className="field-hint">Contexto de regras: {payload.rule_context.status} · {payload.rule_context.versions.length} versão(ões) contribuinte(s).</p>
      </div> : null}
    </section>
  );
}
