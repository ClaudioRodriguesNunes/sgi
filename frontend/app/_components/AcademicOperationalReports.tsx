"use client";

import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import { withSgiBasePath } from "./sgiPath";

type ReportMode = "student" | "operational";
type ReportItem = Record<string, unknown>;
type CourseOption = { course_id: string; code: string; name: string; active?: boolean };
type ReportPage = {
  items?: ReportItem[];
  summary?: Record<string, unknown>;
  page?: { has_more?: boolean; next_cursor?: string | null };
  query_definition?: { reference_at?: string; report_type?: string };
};
type ReportCapabilities = { can_view: boolean; can_export: boolean; can_reprocess: boolean };
type StudentExportScope = { student_id: string; course_id: string };
type TaskView = {
  task_id: string;
  task_type: string;
  status: string;
  failure_code?: string | null;
  failure_recoverable?: boolean;
  cancellable?: boolean;
  reprocessable?: boolean;
  progress?: { current: number; total?: number | null; unit: string } | null;
  result?: { kind: string; href: string } | null;
  export?: { expires_at?: string | null; expired?: boolean };
};

const asyncReportTypes: Record<string, string> = {
  "me/hours": "STUDENT_HOURS_SCOPED",
  "pending-validation": "PENDING_VALIDATION",
  "awaiting-iduff": "AWAITING_IDUFF",
  "rejected-certificates": "REJECTED_CERTIFICATES",
  "student-hours": "STUDENT_HOURS_SCOPED",
  "low-workload-students": "LOW_WORKLOAD_STUDENTS",
  "hours-by-category": "HOURS_BY_CATEGORY",
};

const terminalTaskStates = new Set(["SUCCEEDED", "FAILED_FINAL", "CANCELLED"]);
const taskStatusLabels: Record<string, string> = {
  PENDING: "Aguardando processamento",
  RUNNING: "Em execução",
  RETRY_SCHEDULED: "Nova tentativa agendada",
  SUCCEEDED: "Concluído",
  FAILED_FINAL: "Falha final",
  CANCELLED: "Cancelado",
};

const operationalReports = [
  ["pending-validation", "Pendentes de validação"],
  ["awaiting-iduff", "Aguardando IdUFF"],
  ["rejected-certificates", "Recusados"],
  ["students", "Diretório de alunos"],
  ["student-hours", "Horas por aluno"],
  ["low-workload-students", "Alunos abaixo da carga"],
  ["hours-by-category", "Horas por categoria"],
] as const;

const aggregateReports = new Set(["low-workload-students", "hours-by-category"]);

function isReportCapabilities(value: unknown): value is ReportCapabilities {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const candidate = value as Partial<ReportCapabilities>;
  return typeof candidate.can_view === "boolean"
    && typeof candidate.can_export === "boolean"
    && typeof candidate.can_reprocess === "boolean";
}

function label(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return "—";
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function hours(value: unknown): string {
  return value === null || value === undefined ? "inconclusivo" : `${label(value)} h`;
}

export function AcademicOperationalReports({
  mode,
  courseSource = "/sgi/api/academic/courses",
}: {
  mode: ReportMode;
  courseSource?: string;
}) {
  const [selected, setSelected] = useState(mode === "student" ? "me/hours" : operationalReports[0][0]);
  const [payload, setPayload] = useState<ReportPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [hoursPayload, setHoursPayload] = useState<ReportPage | null>(null);
  const [courses, setCourses] = useState<CourseOption[]>([]);
  const [courseError, setCourseError] = useState<string | null>(null);
  const [courseReloadToken, setCourseReloadToken] = useState(0);
  const [courseId, setCourseId] = useState("");
  const [draft, setDraft] = useState({ q: "", grade_id: "", rule_version_id: "", category_id: "", subcategory_id: "" });
  const [filters, setFilters] = useState(draft);
  const [cursor, setCursor] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [capabilities, setCapabilities] = useState<ReportCapabilities | null>(null);
  const [jobTask, setJobTask] = useState<TaskView | null>(null);
  const [jobError, setJobError] = useState<string | null>(null);
  const [jobBusy, setJobBusy] = useState(false);
  const [pollRetryToken, setPollRetryToken] = useState(0);
  const [scopedStudent, setScopedStudent] = useState<{ student_id: string; course_id: string } | null>(null);
  const [studentExportScope, setStudentExportScope] = useState<StudentExportScope | null>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  const pollCountRef = useRef(0);

  useEffect(() => {
    if (mode !== "operational" || typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const report = params.get("report");
    if (report && operationalReports.some(([value]) => value === report)) {
      setSelected(report);
      setCursor(null);
    }
    const requestedCourse = params.get("course_id");
    if (requestedCourse) setCourseId(requestedCourse);
  }, [mode]);

  useEffect(() => {
    let active = true;
    fetch("/sgi/api/academic/reports/capabilities", { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json().catch(() => null);
        if (!response.ok) throw new Error(body?.detail?.message ?? "Não foi possível consultar as capacidades de relatório.");
        if (!isReportCapabilities(body)) throw new Error("Resposta de autorização incompleta.");
        return body;
      })
      .then((body) => { if (active) setCapabilities(body); })
      .catch(() => { if (active) setCapabilities({ can_view: false, can_export: false, can_reprocess: false }); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (mode !== "student" || (capabilities?.can_view !== true && capabilities?.can_export !== true)) return;
    let active = true;
    Promise.all([
      fetch("/sgi/api/auth/me", { cache: "no-store" }),
      fetch("/sgi/api/academic/profile", { cache: "no-store" }),
    ])
      .then(async ([accountResponse, profileResponse]) => {
        const account = await accountResponse.json().catch(() => null);
        const profile = await profileResponse.json().catch(() => null);
        if (!accountResponse.ok || !profileResponse.ok
          || typeof account?.user_id !== "string"
          || typeof profile?.course_id !== "string") {
          throw new Error("Escopo do aluno indisponível.");
        }
        return { student_id: account.user_id, course_id: profile.course_id };
      })
      .then((scope) => { if (active) setStudentExportScope(scope); })
      .catch(() => { if (active) setStudentExportScope(null); });
    return () => { active = false; };
  }, [capabilities?.can_export, capabilities?.can_view, mode]);

  useEffect(() => {
    if (!jobTask || terminalTaskStates.has(jobTask.status) || pollCountRef.current >= 60) return;
    const timer = window.setTimeout(() => {
      pollCountRef.current += 1;
      void fetch(`/sgi/api/operational/tasks/${encodeURIComponent(jobTask.task_id)}`, { cache: "no-store" })
        .then(async (response) => {
          const body = await response.json().catch(() => null);
          if (!response.ok) {
            if ([401, 403, 404].includes(response.status)) {
              setJobTask(null);
              setCapabilities((current) => current
                ? { ...current, can_view: false, can_export: false, can_reprocess: false }
                : current);
            }
            throw new Error(body?.detail?.message ?? "Não foi possível atualizar a tarefa.");
          }
          setJobError(null);
          setJobTask(body as TaskView);
        })
        .catch((cause: unknown) => {
          setJobError(cause instanceof Error ? cause.message : "Não foi possível atualizar a tarefa.");
          setPollRetryToken((value) => value + 1);
        });
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [jobTask, pollRetryToken]);

  useEffect(() => {
    if (mode !== "operational" || capabilities?.can_view !== true) return;
    let active = true;
    setCourseError(null);
    fetch(courseSource, { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json().catch(() => null);
        if (!response.ok) throw new Error(body?.detail?.message ?? body?.detail ?? "Não foi possível carregar os cursos autorizados.");
        return Array.isArray(body) ? body as CourseOption[] : [];
      })
      .then((body) => { if (active) setCourses(body.filter((course) => course.active !== false)); })
      .catch((cause: unknown) => { if (active) setCourseError(cause instanceof Error ? cause.message : "Não foi possível carregar os cursos autorizados."); });
    return () => { active = false; };
  }, [capabilities?.can_view, courseReloadToken, courseSource, mode]);

  const endpoint = useMemo(() => {
    if (mode === "student") return "/sgi/api/academic/reports/me/hours?page_size=25";
    if (selected === "student-hours") return "/sgi/api/academic/reports/students?page_size=25";
    const params = new URLSearchParams({ page_size: "25" });
    if (aggregateReports.has(selected)) {
      if (!courseId) return null;
      params.set("course_id", courseId);
      for (const [key, value] of Object.entries(filters)) {
        if (value && (selected === "low-workload-students" || key !== "q")) params.set(key, value);
      }
      if (selected === "low-workload-students") {
        params.delete("category_id");
        params.delete("subcategory_id");
      } else {
        params.delete("q");
      }
    }
    if (cursor) params.set("cursor", cursor);
    return `/sgi/api/academic/reports/${selected}?${params.toString()}`;
  }, [courseId, cursor, filters, mode, selected]);

  useEffect(() => {
    if (error) retryRef.current?.focus();
  }, [error]);

  useEffect(() => {
    if (capabilities?.can_view !== true) {
      setPayload(null);
      setError(null);
      setLoading(false);
      return;
    }
    if (!endpoint) {
      setPayload(null);
      setError(null);
      setLoading(false);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    fetch(endpoint, { cache: "no-store" })
      .then(async (response) => {
        const body = await response.json().catch(() => null);
        if (!response.ok) throw new Error(body?.detail?.message ?? "Não foi possível carregar o relatório.");
        return body as ReportPage;
      })
      .then((body) => { if (active) setPayload(body); })
      .catch((cause: unknown) => {
        if (active) {
          setError(cause instanceof Error ? cause.message : "Não foi possível carregar o relatório.");
        }
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [capabilities?.can_view, endpoint, reloadToken]);

  function chooseReport(value: string) {
    setSelected(value);
    setCursor(null);
    setPayload(null);
    setHoursPayload(null);
    setError(null);
    setScopedStudent(null);
    setJobTask(null);
    setJobError(null);
    setPollRetryToken(0);
  }

  function applyFilters(event: FormEvent) {
    event.preventDefault();
    setCursor(null);
    setFilters(draft);
    setReloadToken((value) => value + 1);
  }

  async function loadHours(item: ReportItem) {
    const studentId = label(item.student_id);
    const course = record(item.course);
    const response = await fetch(`/sgi/api/academic/reports/students/${encodeURIComponent(studentId)}/hours?course_id=${encodeURIComponent(label(course.course_id))}&page_size=25`, { cache: "no-store" });
    const body = await response.json().catch(() => null);
    if (!response.ok) throw new Error(body?.detail?.message ?? "Não foi possível carregar as horas do aluno.");
    setHoursPayload(body as ReportPage);
    setScopedStudent({ student_id: studentId, course_id: label(course.course_id) });
  }

  function jobFilters(): Record<string, string> | null {
    if (mode === "student") return studentExportScope;
    if (selected === "student-hours") return scopedStudent;
    if (aggregateReports.has(selected)) {
      if (!courseId) return null;
      const result: Record<string, string> = { course_id: courseId };
      for (const [key, value] of Object.entries(filters)) {
        if (!value) continue;
        if (selected === "low-workload-students" && ["q", "grade_id", "rule_version_id"].includes(key)) result[key] = value;
        if (selected === "hours-by-category" && ["grade_id", "rule_version_id", "category_id", "subcategory_id"].includes(key)) result[key] = value;
      }
      return result;
    }
    return {};
  }

  async function createJob(exportCsv: boolean) {
    const reportType = asyncReportTypes[selected];
    const selectedFilters = jobFilters();
    if (!reportType || selectedFilters === null
      || (exportCsv ? capabilities?.can_export !== true : capabilities?.can_view !== true)) return;
    setJobBusy(true);
    setJobError(null);
    try {
      const response = await fetch(`/sgi/api/academic/reports/${exportCsv ? "exports" : "jobs"}`, {
        method: "POST",
        headers: { "content-type": "application/json", "idempotency-key": globalThis.crypto.randomUUID() },
        body: JSON.stringify({ report_type: reportType, filters: selectedFilters }),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        if ([401, 403, 404].includes(response.status)) {
          setJobTask(null);
          setCapabilities((current) => current
            ? { ...current, can_view: false, can_export: false, can_reprocess: false }
            : current);
        }
        throw new Error(body?.detail?.message ?? "Não foi possível criar a tarefa.");
      }
      pollCountRef.current = 0;
      setPollRetryToken(0);
      setJobTask(body.task as TaskView);
    } catch (cause) {
      setJobError(cause instanceof Error ? cause.message : "Não foi possível criar a tarefa.");
    } finally {
      setJobBusy(false);
    }
  }

  async function taskAction(action: "cancel" | "reprocess") {
    if (!jobTask) return;
    setJobBusy(true);
    setJobError(null);
    try {
      const response = await fetch(`/sgi/api/operational/tasks/${encodeURIComponent(jobTask.task_id)}/${action}`, { method: "POST" });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        if ([401, 403, 404].includes(response.status)) {
          setJobTask(null);
          setCapabilities((current) => current
            ? { ...current, can_view: false, can_export: false, can_reprocess: false }
            : current);
        }
        throw new Error(body?.detail?.message ?? `Não foi possível ${action === "cancel" ? "cancelar" : "reprocessar"} a tarefa.`);
      }
      pollCountRef.current = 0;
      if (body.task) setJobTask(body.task as TaskView);
      else setJobTask({ ...jobTask, status: "PENDING", reprocessable: false, cancellable: true, result: null });
    } catch (cause) {
      setJobError(cause instanceof Error ? cause.message : "A ação sobre a tarefa falhou.");
    } finally {
      setJobBusy(false);
    }
  }

  const items = payload?.items ?? [];
  const isAggregate = aggregateReports.has(selected);
  const canCreateAsyncTask = mode === "student"
    ? studentExportScope !== null
    : selected !== "student-hours" || scopedStudent !== null;

  if (capabilities === null) {
    return <section className="registration-form" aria-labelledby="academic-operational-reports-title">
      <p className="card-label">Relatórios operacionais</p>
      <h2 id="academic-operational-reports-title">Consultas paginadas do SGI</h2>
      <p role="status">Verificando autorização efetiva...</p>
    </section>;
  }

  if (!capabilities.can_view) {
    return <section className="registration-form" aria-labelledby="academic-operational-reports-title">
      <p className="card-label">Relatórios operacionais</p>
      <h2 id="academic-operational-reports-title">Consultas paginadas do SGI</h2>
      <p role="status">Relatórios indisponíveis para a autorização efetiva desta sessão.</p>
    </section>;
  }

  return (
    <section className="registration-form" aria-labelledby="academic-operational-reports-title">
      <p className="card-label">Relatórios operacionais</p>
      <h2 id="academic-operational-reports-title">Consultas paginadas do SGI</h2>
      {mode === "operational" ? (
        <nav aria-label="Tipos de relatório" className="notice-list">
          {operationalReports.map(([value, text]) => (
            <button type="button" key={value} onClick={() => chooseReport(value)} aria-pressed={selected === value}>{text}</button>
          ))}
        </nav>
      ) : <p className="field-hint">Resumo da carga horária do aluno autenticado.</p>}

      {mode === "operational" && isAggregate ? (
        <form onSubmit={applyFilters} aria-label="Filtros do relatório operacional">
          <label htmlFor="report-course">Curso autorizado</label>
          <select id="report-course" value={courseId} onChange={(event) => { setCourseId(event.target.value); setCursor(null); }} required>
            <option value="">Selecione um curso</option>
            {courses.map((course) => <option key={course.course_id} value={course.course_id}>{course.code} — {course.name}</option>)}
          </select>
          {courseError ? <div className="form-feedback error" role="alert"><p>{courseError}</p><button type="button" onClick={() => setCourseReloadToken((value) => value + 1)}>Recarregar cursos</button></div> : null}
          <label htmlFor="report-grade">Grade curricular (opcional)</label>
          <input id="report-grade" value={draft.grade_id} maxLength={80} onChange={(event) => setDraft({ ...draft, grade_id: event.target.value })} />
          <label htmlFor="report-rule-version">Versão de regra (opcional)</label>
          <input id="report-rule-version" value={draft.rule_version_id} maxLength={80} onChange={(event) => setDraft({ ...draft, rule_version_id: event.target.value })} />
          {selected === "low-workload-students" ? <>
            <label htmlFor="report-search">Aluno ou matrícula (opcional)</label>
            <input id="report-search" value={draft.q} maxLength={80} onChange={(event) => setDraft({ ...draft, q: event.target.value })} />
          </> : <>
            <label htmlFor="report-category">Categoria (opcional)</label>
            <input id="report-category" value={draft.category_id} maxLength={80} onChange={(event) => setDraft({ ...draft, category_id: event.target.value })} />
            <label htmlFor="report-subcategory">Subcategoria (opcional)</label>
            <input id="report-subcategory" value={draft.subcategory_id} maxLength={80} onChange={(event) => setDraft({ ...draft, subcategory_id: event.target.value })} />
          </>}
          <button type="submit" disabled={!courseId}>Aplicar filtros</button>
        </form>
      ) : null}

      {Boolean(asyncReportTypes[selected]) && canCreateAsyncTask ? (
        <div className="notice-list" aria-label="Ações assíncronas do relatório">
          <button type="button" disabled={jobBusy || jobFilters() === null} onClick={() => void createJob(false)}>{mode === "student" ? "Gerar snapshot das minhas horas" : "Gerar snapshot assíncrono"}</button>
          {mode === "operational" && capabilities?.can_export ? <button type="button" disabled={jobBusy || jobFilters() === null} onClick={() => void createJob(true)}>Exportar CSV</button> : null}
        </div>
      ) : null}

      {jobError ? <div role="alert" className="form-feedback error"><p>{jobError}</p></div> : null}
      {jobTask ? <TaskProgress task={jobTask} busy={jobBusy} canReprocess={capabilities.can_reprocess} canView={capabilities.can_view} canExport={capabilities.can_export} onAction={taskAction} /> : null}

      {isAggregate && !courseId ? <p>Selecione um curso autorizado para consultar o relatório.</p> : null}
      {loading ? <p role="status">Carregando relatório...</p> : null}
      {error ? <div role="alert" className="form-feedback error"><p>{error}</p><button ref={retryRef} type="button" onClick={() => setReloadToken((value) => value + 1)}>Tentar novamente</button></div> : null}
      {!loading && !error && payload?.query_definition?.reference_at ? <p className="field-hint">Referência da consulta: {payload.query_definition.reference_at}</p> : null}
      {!loading && !error && mode === "student" && payload?.summary ? (
        <HoursDefinition totals={payload.summary} status={payload.summary.calculation_status} />
      ) : null}
      {!loading && !error && payload && items.length === 0 ? <p>Nenhum registro encontrado.</p> : null}

      {!loading && !error && items.length > 0 ? (
        <ul className="certificate-history-list">
          {items.map((item, index) => selected === "low-workload-students"
            ? <LowWorkloadRow key={label(record(item.student).user_id ?? index)} item={item} />
            : selected === "hours-by-category"
              ? <HoursByCategoryRow key={`${label(record(item.group_key).course_id)}-${index}`} item={item} />
              : <GenericRow key={label(item.certificate_id ?? item.student_id ?? index)} item={item} selected={selected} onLoadHours={loadHours} onError={setError} />)}
        </ul>
      ) : null}

      {selected === "student-hours" && hoursPayload?.summary ? <HoursDefinition totals={hoursPayload.summary} /> : null}
      {!loading && !error && payload?.page?.has_more && payload.page.next_cursor ? (
        <button type="button" onClick={() => setCursor(payload.page?.next_cursor ?? null)}>Próxima página</button>
      ) : null}
    </section>
  );
}

function TaskProgress({
  task,
  busy,
  canReprocess,
  canView,
  canExport,
  onAction,
}: {
  task: TaskView;
  busy: boolean;
  canReprocess: boolean;
  canView: boolean;
  canExport: boolean;
  onAction: (action: "cancel" | "reprocess") => Promise<void>;
}) {
  const expired = task.export?.expired === true;
  const status = expired
    ? "Exportação expirada"
    : task.status === "FAILED_FINAL" && task.failure_recoverable
      ? "Falha recuperável após as tentativas automáticas"
      : taskStatusLabels[task.status] ?? task.status;
  return <section className="form-feedback" aria-labelledby="report-task-title">
    <h3 id="report-task-title">Acompanhamento da tarefa</h3>
    <p aria-live="polite" role="status">{status}</p>
    <p className="field-hint">Referência segura: {task.task_id}</p>
    {task.status === "RUNNING" && task.progress?.total === null ? (
      <p>Progresso indeterminado{task.progress ? `; ${task.progress.current} linhas confirmadas` : ""}.</p>
    ) : null}
    {task.status === "RUNNING" && task.progress?.total != null ? (
      <progress value={task.progress.current} max={task.progress.total} aria-label="Progresso da tarefa" />
    ) : null}
    {task.failure_code ? <p>Motivo seguro: {task.failure_code}</p> : null}
    <div className="notice-list">
      {task.cancellable ? <button type="button" disabled={busy} onClick={() => void onAction("cancel")}>Cancelar tarefa</button> : null}
      {task.reprocessable && canReprocess ? <button type="button" disabled={busy} onClick={() => void onAction("reprocess")}>Reprocessar tarefa</button> : null}
      {task.status === "SUCCEEDED" && task.result?.kind === "REPORT_SNAPSHOT" && canView ? <a href={withSgiBasePath(task.result.href)}>Consultar snapshot concluído</a> : null}
      {task.status === "SUCCEEDED" && task.result?.kind === "CSV_EXPORT" && !expired && canExport ? <a href={withSgiBasePath(task.result.href)}>Baixar CSV</a> : null}
    </div>
    {task.export?.expires_at && !expired ? <p className="field-hint">Download disponível até {task.export.expires_at}.</p> : null}
  </section>;
}

function HoursDefinition({ totals, status }: { totals: Record<string, unknown>; status?: unknown }) {
  return <dl className="certificate-history-details">
    <div><dt>Horas declaradas</dt><dd>{hours(totals.declared_hours)}</dd></div>
    <div><dt>Horas calculadas</dt><dd>{hours(totals.calculated_hours)}</dd></div>
    <div><dt>Horas aprovadas</dt><dd>{hours(totals.approved_hours)}</dd></div>
    {status ? <div><dt>Status do cálculo</dt><dd>{label(status)}</dd></div> : null}
  </dl>;
}

function LowWorkloadRow({ item }: { item: ReportItem }) {
  const student = record(item.student);
  const course = record(item.course);
  const grade = record(item.grade);
  const criterion = record(item.criterion);
  const totals = record(item.totals);
  const targetRule = record(item.target_rule);
  const contributingVersions = Array.isArray(item.contributing_rule_versions)
    ? item.contributing_rule_versions.map((value) => label(record(value).version_id)).join(", ")
    : "";
  const limitations = Array.isArray(item.limitations) ? item.limitations : [];
  const inconclusive = item.classification === "INCONCLUSIVE";
  return <li className="certificate-history-item">
    <strong>{label(student.name)} — {label(student.enrollment)}</strong>
    <span>{label(course.code)} · {label(grade.name)}</span>
    <span role="status" className={`form-feedback ${inconclusive ? "warning" : "error"}`}>
      {inconclusive ? "Cálculo inconclusivo" : `Faltam ${hours(criterion.missing_hours)}`}
    </span>
    <HoursDefinition totals={totals} />
    <span>Critério: horas AC aprovadas; mínimo {hours(criterion.minimum_required_hours)}.</span>
    <span>Versão-alvo: {label(targetRule.version_number)} · checksum {label(targetRule.checksum)}</span>
    {contributingVersions ? <span>Versões históricas contribuintes: {contributingVersions}</span> : null}
    {limitations.map((value, index) => <span key={`${label(record(value).code)}-${index}`}>Limitação: {label(record(value).message)}</span>)}
  </li>;
}

function HoursByCategoryRow({ item }: { item: ReportItem }) {
  const category = record(item.category);
  const subcategory = record(item.subcategory);
  const grade = record(item.grade);
  const rule = record(item.rule_snapshot);
  const limitations = Array.isArray(item.limitations) ? item.limitations : [];
  return <li className="certificate-history-item">
    <strong>{label(category.name ?? category.category_id)}{subcategory.subcategory_id ? ` / ${label(subcategory.name ?? subcategory.subcategory_id)}` : ""}</strong>
    <span>Grade: {label(grade.name ?? grade.grade_id)} · versão: {label(rule.version_number ?? rule.version_id)}</span>
    <span>Classificação: {label(item.classification_status)} · cálculo: {label(item.calculation_status)}</span>
    <HoursDefinition totals={record(item.totals)} />
    <span>Contribuições consolidadas: {label(item.contributions_count)}</span>
    {limitations.map((value, index) => <span key={`${label(record(value).code)}-${index}`}>Limitação: {label(record(value).message)}</span>)}
  </li>;
}

function GenericRow({ item, selected, onLoadHours, onError }: { item: ReportItem; selected: string; onLoadHours: (item: ReportItem) => Promise<void>; onError: (message: string) => void }) {
  const student = record(item.student);
  const course = record(item.course);
  return <li className="certificate-history-item">
    <strong>{label(item.activity_title ?? student.name ?? item.name ?? item.certificate_id)}</strong>
    <span>{label(item.docente_status ?? item.institutional_status ?? course.name ?? item.enrollment)}</span>
    {selected === "student-hours" ? <button type="button" onClick={() => { void onLoadHours(item).catch((cause: unknown) => onError(cause instanceof Error ? cause.message : "Não foi possível carregar as horas do aluno.")); }}>Ver horas</button> : null}
  </li>;
}
