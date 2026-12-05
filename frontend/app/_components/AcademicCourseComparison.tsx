"use client";

import { useEffect, useMemo, useRef, useState } from "react";

type GradeOption = { grade_id: string; name: string };
type CourseOption = { course_id: string; code: string; name: string; grades: GradeOption[] };
type Metric = { key: string; value: number | null; unit: string; state: string; availability: string; formula: string; limitations?: { code: string; message: string }[] };
type Side = { course: { course_id: string; code: string; name: string }; grade: { grade_id: string; name: string }; metrics: Metric[]; limitations?: { code: string; message: string }[]; breakdowns?: unknown[]; rule_context?: { versions?: { version_id: string; checksum: string }[] } };
type ComparisonPayload = { sides: Side[]; query_definition?: { reference_at?: string }; correlation_id?: string };
type Feedback = { kind: "error" | "warning"; message: string } | null;

function messageFrom(payload: unknown): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = payload.detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail === "object" && "message" in detail && typeof detail.message === "string") return detail.message;
  }
  return "Não foi possível concluir a comparação.";
}

function value(value: number | null, availability: string) {
  if (availability === "ABSENT") return "Ausente (sem registros elegíveis)";
  if (value === null) return "Inconclusivo";
  return `${value} h`;
}

export function AcademicCourseComparison() {
  const [courses, setCourses] = useState<CourseOption[]>([]);
  const [selections, setSelections] = useState([{ course_id: "", grade_id: "" }, { course_id: "", grade_id: "" }]);
  const [filters, setFilters] = useState({ reference_semester: "", rule_version_id: "", category_id: "", subcategory_id: "" });
  const [result, setResult] = useState<ComparisonPayload | null>(null);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const feedbackRef = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    let active = true;
    fetch("/sgi/api/academic/reports/authorized-course-grades", { cache: "no-store" })
      .then(async (response) => { const body = await response.json().catch(() => null); if (!response.ok) throw new Error(messageFrom(body)); return body as CourseOption[]; })
      .then((body) => {
        if (!active) return;
        setCourses(body);
        const pairs = body.flatMap((course) => course.grades.map((grade) => ({ course_id: course.course_id, grade_id: grade.grade_id })));
        setSelections([pairs[0] ?? { course_id: "", grade_id: "" }, pairs[1] ?? pairs[0] ?? { course_id: "", grade_id: "" }]);
      })
      .catch((error: unknown) => active && setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível carregar as grades autorizadas." }))
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, []);

  useEffect(() => { if (feedback) feedbackRef.current?.focus(); }, [feedback]);

  const availablePairs = useMemo(() => new Set(courses.flatMap((course) => course.grades.map((grade) => `${course.course_id}:${grade.grade_id}`))), [courses]);

  function setCourse(index: number, courseId: string) {
    const course = courses.find((item) => item.course_id === courseId);
    setSelections((current) => current.map((selection, currentIndex) => currentIndex === index ? { course_id: courseId, grade_id: course?.grades[0]?.grade_id ?? "" } : selection));
  }

  async function compare() {
    setBusy(true); setFeedback(null); setResult(null);
    if (selections.some((selection) => !availablePairs.has(`${selection.course_id}:${selection.grade_id}`))) {
      setFeedback({ kind: "warning", message: "Selecione duas combinações válidas de curso e grade." }); setBusy(false); return;
    }
    try {
      const response = await fetch("/sgi/api/academic/reports/course-comparison", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ selections, ...filters }), cache: "no-store" });
      const body = await response.json().catch(() => null);
      if (!response.ok) throw new Error(messageFrom(body));
      setResult(body as ComparisonPayload);
    } catch (error: unknown) { setFeedback({ kind: "error", message: error instanceof Error ? error.message : "Não foi possível concluir a comparação." }); }
    finally { setBusy(false); }
  }

  return (
    <section className="registration-form" aria-labelledby="course-comparison-title">
      <div><p className="card-label">Relatório operacional</p><h3 id="course-comparison-title">Comparar cursos e grades</h3><p>Selecione pares autorizados. Cada lado mantém sua própria versão de regra, checksum e população.</p></div>
      {loading ? <p role="status">Carregando cursos autorizados...</p> : null}
      {feedback ? <p ref={feedbackRef} tabIndex={-1} role={feedback.kind === "error" ? "alert" : "status"} className={`form-feedback ${feedback.kind}`}>{feedback.message}</p> : null}
      {!loading && courses.length === 0 ? <p role="status">Nenhum curso com grade disponível para comparação.</p> : null}
      <div className="admin-form-stack" aria-label="Seleções de comparação">
        {selections.map((selection, index) => {
          const course = courses.find((item) => item.course_id === selection.course_id);
          return <fieldset key={index} className="admin-form-stack"><legend>Lado {index + 1}</legend><label className="form-field"><span className="field-label">Curso</span><select value={selection.course_id} onChange={(event) => setCourse(index, event.target.value)}><option value="">Selecione</option>{courses.map((item) => <option key={item.course_id} value={item.course_id}>{item.code} · {item.name}</option>)}</select></label><label className="form-field"><span className="field-label">Grade</span><select value={selection.grade_id} onChange={(event) => setSelections((current) => current.map((item, currentIndex) => currentIndex === index ? { ...item, grade_id: event.target.value } : item))} disabled={!course}><option value="">Selecione</option>{course?.grades.map((grade) => <option key={grade.grade_id} value={grade.grade_id}>{grade.name}</option>)}</select></label></fieldset>;
        })}
      </div>
      <div className="admin-form-stack"><p className="field-label">Filtros comuns suportados</p><div className="admin-course-grid"><label className="form-field"><span className="field-label">Semestre de referência</span><input placeholder="2026.1" value={filters.reference_semester} onChange={(event) => setFilters({ ...filters, reference_semester: event.target.value })} /></label><label className="form-field"><span className="field-label">Versão da regra</span><input value={filters.rule_version_id} onChange={(event) => setFilters({ ...filters, rule_version_id: event.target.value })} /></label><label className="form-field"><span className="field-label">Categoria</span><input value={filters.category_id} onChange={(event) => setFilters({ ...filters, category_id: event.target.value })} /></label><label className="form-field"><span className="field-label">Subcategoria</span><input value={filters.subcategory_id} onChange={(event) => setFilters({ ...filters, subcategory_id: event.target.value })} /></label></div></div>
      <button type="button" onClick={() => void compare()} disabled={busy || loading || courses.length === 0}>{busy ? "Comparando..." : "Comparar lados"}</button>
      {result ? <div aria-live="polite"><p className="card-label">Referência UTC: {result.query_definition?.reference_at ?? "—"}</p><div className="admin-course-grid">{result.sides.map((side) => <article key={`${side.course.course_id}:${side.grade.grade_id}`} className="admin-form-stack"><h4>{side.course.code} · {side.course.name}</h4><p>{side.grade.name}</p><ul className="admin-account-list">{side.metrics.map((metric) => <li key={metric.key}><div><strong>{metric.key}</strong><span>{value(metric.value, metric.availability)} · {metric.state} · {metric.availability}</span></div></li>)}</ul><p>Breakdown: {side.breakdowns?.length ?? 0} linhas.</p>{side.limitations?.length ? <ul>{side.limitations.map((limitation) => <li key={limitation.code}>{limitation.message}</li>)}</ul> : <p>Sem limitações registradas.</p>}<p>Versões: {side.rule_context?.versions?.map((version) => `${version.version_id} · ${version.checksum}`).join(", ") || "—"}</p></article>)}</div></div> : null}
    </section>
  );
}
