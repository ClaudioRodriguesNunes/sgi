"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";

import {
  catalogErrorFeedback,
  errorMessage,
  ifMatch,
  requestAdminCatalogJson,
  requestCatalogJson,
} from "../_components/academicCatalogApi";
import {
  hasPersistedApproval,
  successionEventLabel,
  successionEventNote,
  successionStateLabel,
} from "../_components/gradeSuccessionPresentation";

type CatalogState = "DRAFT" | "ACTIVE" | "SUPERSEDED" | "INACTIVE";
type Course = { course_id: string; name: string; code: string; active: boolean; administrative_status: string; version: number };
type Grade = { grade_id: string; course_id: string; name: string; active: boolean; admission_year_start: number | null; admission_year_end: number | null; administrative_status: string; version: number };
type GradeSuccession = { succession_id: string; course_id: string; source_grade_id: string; source_grade_name: string; target_grade_id: string; target_grade_name: string; effective_from: string; effective_to: string | null; source_reference: string; active: boolean; created_at: string; state: string; state_version: number; approved_by?: string | null; approved_at?: string | null };
type GradeSuccessionOption = { grade_id: string; name: string; active: boolean; administrative_status: string; admission_year_start: number | null; admission_year_end: number | null };
type GradeSuccessionEvent = { event_id: string; succession_id: string; course_id: string; source_grade_id: string; target_grade_id: string; event_type: string; previous_state: string | null; new_state: string; snapshot: Record<string, unknown>; actor_user_id: string | null; state_version: number; occurred_at: string };
type AcademicActivity = { activity_id: string; course_id: string; grade_id: string; name: string; description: string | null; required_hours: number; state: CatalogState; version: number; created_by: string; created_at: string; approved_by: string | null; approved_at: string | null };
type Feedback = { kind: "success" | "warning" | "error"; message: string } | null;

function statusLabel(state: string): string {
  return state === "DRAFT" ? "DRAFT · aguardando aprovação pedagógica" : state;
}

function monthDate(value: string) { return value ? `${value}-01` : null; }
function monthLabel(value: string | null) {
  if (!value) return "em aberto";
  const match = value.match(/^(\d{4})-(\d{2})/);
  return match ? `${match[2]}/${match[1]}` : value;
}
function authorLabel(actorUserId: string | null | undefined) {
  const normalized = typeof actorUserId === "string" ? actorUserId.trim() : "";
  return normalized ? `Autor (ID institucional): ${normalized}` : "Autoria não disponível";
}

export function AcademicCatalogAdmin() {
  const [courses, setCourses] = useState<Course[]>([]);
  const [grades, setGrades] = useState<Grade[]>([]);
  const [activities, setActivities] = useState<AcademicActivity[]>([]);
  const [successions, setSuccessions] = useState<GradeSuccession[]>([]);
  const [successionOptions, setSuccessionOptions] = useState<GradeSuccessionOption[]>([]);
  const [courseId, setCourseId] = useState("");
  const [gradeId, setGradeId] = useState("");
  const [loading, setLoading] = useState(true);
  const [activitiesLoading, setActivitiesLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const feedbackRef = useRef<HTMLParagraphElement>(null);
  const [courseName, setCourseName] = useState("");
  const [courseCode, setCourseCode] = useState("");
  const [editingCourse, setEditingCourse] = useState<Course | null>(null);
  const [gradeName, setGradeName] = useState("");
  const [yearStart, setYearStart] = useState("");
  const [yearEnd, setYearEnd] = useState("");
  const [editingGrade, setEditingGrade] = useState<Grade | null>(null);
  const [activityName, setActivityName] = useState("");
  const [activityDescription, setActivityDescription] = useState("");
  const [activityHours, setActivityHours] = useState("0");
  const [successionTargetId, setSuccessionTargetId] = useState("");
  const [successionEffectiveFrom, setSuccessionEffectiveFrom] = useState(() => new Date().toISOString().slice(0, 7));
  const [successionEffectiveTo, setSuccessionEffectiveTo] = useState("");
  const [successionReference, setSuccessionReference] = useState("");
  const [editingSuccessionId, setEditingSuccessionId] = useState<string | null>(null);
  const [editingSuccessionTargetName, setEditingSuccessionTargetName] = useState("");
  const [successionHistory, setSuccessionHistory] = useState<Record<string, GradeSuccessionEvent[]>>({});
  const [successionHistoryErrors, setSuccessionHistoryErrors] = useState<Record<string, string>>({});

  async function loadCourses(preferred = courseId) {
    setLoading(true);
    try {
      const loaded = await requestAdminCatalogJson<Course[]>("courses");
      setCourses(loaded);
      const selected = loaded.some((item) => item.course_id === preferred) ? preferred : loaded[0]?.course_id ?? "";
      setCourseId(selected);
      setFeedback(null);
    } catch (error) {
      setFeedback({ kind: "error", message: errorMessage(error, "Falha ao carregar cursos.") });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void loadCourses(""); }, []);
  useEffect(() => { if (feedback) feedbackRef.current?.focus(); }, [feedback]);

  useEffect(() => {
    setGradeId(""); setGrades([]); setActivities([]);
    if (!courseId) return;
    let active = true;
    requestAdminCatalogJson<Grade[]>(`courses/${courseId}/grades`)
      .then((loaded) => {
        if (!active) return;
        setGrades(loaded); setGradeId(loaded[0]?.grade_id ?? "");
      })
      .catch((error) => active && setFeedback(catalogErrorFeedback(error)));
    return () => { active = false; };
  }, [courseId]);

  useEffect(() => {
    setActivities([]);
    setSuccessions([]); setSuccessionOptions([]); setSuccessionTargetId(""); setEditingSuccessionId(null); setSuccessionHistory({}); setSuccessionHistoryErrors({});
    if (!courseId || !gradeId) return;
    let active = true;
    setActivitiesLoading(true);
    requestCatalogJson<AcademicActivity[]>(`courses/${courseId}/grades/${gradeId}/activities`)
      .then((loaded) => active && setActivities(loaded))
      .catch((error) => active && setFeedback(catalogErrorFeedback(error)))
      .finally(() => active && setActivitiesLoading(false));
    return () => { active = false; };
  }, [courseId, gradeId]);

  useEffect(() => {
    if (!courseId || !gradeId) return;
    let active = true;
    Promise.all([
      requestAdminCatalogJson<GradeSuccession[]>(`courses/${courseId}/grades/${gradeId}/successions`),
      requestAdminCatalogJson<GradeSuccessionOption[]>(`courses/${courseId}/grades/${gradeId}/succession-options`),
    ])
      .then(([loadedSuccessions, loadedOptions]) => {
        if (!active) return;
        setSuccessions(loadedSuccessions);
        setSuccessionOptions(loadedOptions);
        setSuccessionTargetId(loadedOptions[0]?.grade_id ?? "");
      })
      .catch((error) => active && setFeedback(catalogErrorFeedback(error)));
    return () => { active = false; };
  }, [courseId, gradeId]);

  function showError(error: unknown) { setFeedback(catalogErrorFeedback(error)); }

  async function submitCourse(event: FormEvent) {
    event.preventDefault(); setSaving(true); setFeedback(null);
    try {
      const path = editingCourse ? `courses/${editingCourse.course_id}` : "courses";
      const saved = await requestAdminCatalogJson<Course>(path, {
        method: editingCourse ? "PUT" : "POST",
        headers: { "content-type": "application/json", ...(editingCourse ? ifMatch(editingCourse.version) : {}) },
        body: JSON.stringify({ name: courseName, code: courseCode }),
      });
      setCourseName(""); setCourseCode(""); setEditingCourse(null);
      await loadCourses(saved.course_id);
      setFeedback({ kind: "success", message: editingCourse ? "Curso atualizado." : "Curso criado em DRAFT." });
    } catch (error) { showError(error); } finally { setSaving(false); }
  }

  async function activateSelectedCourse() {
    const course = courses.find((item) => item.course_id === courseId);
    if (!course || course.administrative_status !== "DRAFT") return;
    setSaving(true); setFeedback(null);
    try {
      const activated = await requestAdminCatalogJson<Course>(`courses/${course.course_id}/activate`, {
        method: "POST",
        headers: ifMatch(course.version),
      });
      await loadCourses(activated.course_id);
      window.dispatchEvent(new CustomEvent("sgi:academic-catalog-changed"));
      setFeedback({ kind: "success", message: "Curso ativado administrativamente; a aprovação pedagógica permanece com o Professor Validador." });
    } catch (error) { showError(error); } finally { setSaving(false); }
  }

  async function submitGrade(event: FormEvent) {
    event.preventDefault(); if (!courseId) return;
    setSaving(true); setFeedback(null);
    try {
      const path = editingGrade ? `courses/${courseId}/grades/${editingGrade.grade_id}` : `courses/${courseId}/grades`;
      const saved = await requestAdminCatalogJson<Grade>(path, {
        method: editingGrade ? "PUT" : "POST",
        headers: { "content-type": "application/json", ...(editingGrade ? ifMatch(editingGrade.version) : {}) },
        body: JSON.stringify({ name: gradeName, admission_year_start: yearStart ? Number(yearStart) : null, admission_year_end: yearEnd ? Number(yearEnd) : null }),
      });
      setGradeName(""); setYearStart(""); setYearEnd(""); setEditingGrade(null);
      const loaded = await requestAdminCatalogJson<Grade[]>(`courses/${courseId}/grades`);
      setGrades(loaded); setGradeId(saved.grade_id);
      setFeedback({ kind: "success", message: editingGrade ? "Grade atualizada." : "Grade criada em DRAFT." });
    } catch (error) { showError(error); } finally { setSaving(false); }
  }

  async function submitActivity(event: FormEvent) {
    event.preventDefault(); if (!courseId || !gradeId) return;
    setSaving(true); setFeedback(null);
    try {
      const created = await requestAdminCatalogJson<AcademicActivity>(`courses/${courseId}/grades/${gradeId}/activities`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ name: activityName, description: activityDescription || null, required_hours: Number(activityHours) }),
      });
      setActivityName(""); setActivityDescription(""); setActivityHours("0");
      setActivities((current) => [...current, created]);
      setFeedback({ kind: "success", message: "AC estrutural criada em DRAFT; aprovação e conteúdo pertencem ao Professor Validador delegado." });
    } catch (error) { showError(error); } finally { setSaving(false); }
  }

  async function submitSuccession(event: FormEvent) {
    event.preventDefault(); if (!courseId || !gradeId || !successionTargetId) return;
    setSaving(true); setFeedback(null);
    try {
      const editing = editingSuccessionId ? successions.find((item) => item.succession_id === editingSuccessionId) : null;
      const saved = await requestAdminCatalogJson<GradeSuccession>(editing ? `courses/${courseId}/grades/${gradeId}/successions/${editing.succession_id}` : `courses/${courseId}/grades/${gradeId}/successions`, {
        method: editing ? "PUT" : "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          target_grade_id: successionTargetId,
          effective_from: monthDate(successionEffectiveFrom),
          effective_to: monthDate(successionEffectiveTo),
          source_reference: successionReference,
          ...(editing ? { expected_state_version: editing.state_version } : {}),
        }),
      });
      setSuccessions((current) => editing ? current.map((item) => item.succession_id === saved.succession_id ? saved : item) : [...current, saved]);
      if (!editing) setSuccessionOptions((current) => current.filter((option) => option.grade_id !== saved.target_grade_id));
      setSuccessionTargetId(""); setSuccessionReference(""); setSuccessionEffectiveTo(""); setEditingSuccessionId(null); setEditingSuccessionTargetName("");
      setFeedback({ kind: "success", message: editing ? "Configuração da sucessão salva; a relação continua em preparação." : "Sucessão criada em preparação; ainda não produz efeito institucional." });
    } catch (error) { showError(error); } finally { setSaving(false); }
  }

  function editSuccession(item: GradeSuccession) {
    if (item.state !== "PREPARATION") return;
    setEditingSuccessionId(item.succession_id); setEditingSuccessionTargetName(item.target_grade_name); setSuccessionTargetId(item.target_grade_id);
    setSuccessionEffectiveFrom(item.effective_from.slice(0, 7)); setSuccessionEffectiveTo(item.effective_to?.slice(0, 7) ?? ""); setSuccessionReference(item.source_reference); setFeedback(null);
  }

  async function loadSuccessionHistory(item: GradeSuccession) {
    setSuccessionHistory((current) => { const next = { ...current }; delete next[item.succession_id]; return next; });
    setSuccessionHistoryErrors((current) => { const next = { ...current }; delete next[item.succession_id]; return next; });
    try {
      const events = await requestAdminCatalogJson<GradeSuccessionEvent[]>(`courses/${courseId}/grades/${gradeId}/successions/${item.succession_id}/history`);
      setSuccessionHistory((current) => ({ ...current, [item.succession_id]: events }));
    } catch (error) {
      setSuccessionHistoryErrors((current) => ({ ...current, [item.succession_id]: errorMessage(error, "Falha ao carregar o histórico da sucessão.") }));
      showError(error);
    }
  }

  async function transitionSuccession(item: GradeSuccession, action: "submit" | "approve" | "inactivate") {
    setSaving(true); setFeedback(null);
    try {
      const updated = await requestAdminCatalogJson<GradeSuccession>(`courses/${courseId}/grades/${gradeId}/successions/${item.succession_id}/${action}`, {
        method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ expected_state_version: item.state_version }),
      });
      setSuccessions((current) => current.map((candidate) => candidate.succession_id === updated.succession_id ? updated : candidate));
      setFeedback({ kind: "success", message: action === "submit" ? "Sucessão submetida; aguarda aprovação autorizada." : action === "approve" ? "Sucessão aprovada; ficará elegível somente enquanto ativa e vigente." : "Sucessão inativada; o histórico foi preservado." });
    } catch (error) { showError(error); } finally { setSaving(false); }
  }

  return (
    <section className="registration-form" aria-labelledby="catalog-admin-title">
      <div><p className="card-label">Catálogo estrutural</p><h3 id="catalog-admin-title">Cursos, Grades e ACs</h3></div>
      <p>O Administrador mantém a estrutura e pode aprovar sucessões com a capacidade institucional autorizada. A elegibilidade para alunos depende de aprovação, ativação e vigência.</p>
      {loading ? <p role="status">Carregando catálogo...</p> : null}
      {feedback ? <p ref={feedbackRef} tabIndex={-1} className={`form-feedback ${feedback.kind}`} role={feedback.kind === "success" ? "status" : "alert"}>{feedback.message}</p> : null}
      {!loading && courses.length === 0 ? <p role="status">Nenhum curso cadastrado.</p> : null}

      <form className="admin-form-stack" onSubmit={submitCourse} aria-label="Curso estrutural">
        <label className="form-field"><span className="field-label">Nome do curso</span><input value={courseName} onChange={(event) => setCourseName(event.target.value)} required /></label>
        <label className="form-field"><span className="field-label">Código do curso</span><input value={courseCode} onChange={(event) => setCourseCode(event.target.value)} required /></label>
        <button disabled={saving}>{editingCourse ? "Salvar curso" : "Criar curso"}</button>
      </form>
      <label className="form-field"><span className="field-label">Curso selecionado</span><select value={courseId} onChange={(event) => setCourseId(event.target.value)}><option value="">Selecione</option>{courses.map((course) => <option key={course.course_id} value={course.course_id}>{course.code} · {course.name} · {course.administrative_status} · v{course.version}</option>)}</select></label>
      {courses.filter((item) => item.course_id === courseId).map((course) => <div key={course.course_id} className="admin-form-stack">
        <button type="button" onClick={() => { setEditingCourse(course); setCourseName(course.name); setCourseCode(course.code); }}>Editar curso</button>
        {course.administrative_status === "DRAFT" ? <button type="button" onClick={() => void activateSelectedCourse()} disabled={saving}>Ativar curso</button> : null}
      </div>)}

      {courseId ? <form className="admin-form-stack" onSubmit={submitGrade} aria-label="Grade estrutural">
        <label className="form-field"><span className="field-label">Nome da Grade</span><input value={gradeName} onChange={(event) => setGradeName(event.target.value)} required /></label>
        <label className="form-field"><span className="field-label">Ano inicial</span><input type="number" min="1950" max="2200" value={yearStart} onChange={(event) => setYearStart(event.target.value)} /></label>
        <label className="form-field"><span className="field-label">Ano final</span><input type="number" min="1950" max="2200" value={yearEnd} onChange={(event) => setYearEnd(event.target.value)} /></label>
        <button disabled={saving}>{editingGrade ? "Salvar Grade" : "Criar Grade"}</button>
      </form> : null}
      {courseId && grades.length === 0 ? <p role="status">Nenhuma Grade neste curso.</p> : null}
      <label className="form-field"><span className="field-label">Grade selecionada</span><select value={gradeId} onChange={(event) => setGradeId(event.target.value)} disabled={!courseId}><option value="">Selecione</option>{grades.map((grade) => <option key={grade.grade_id} value={grade.grade_id}>{grade.name} · {grade.administrative_status} · v{grade.version}</option>)}</select></label>
      {grades.filter((item) => item.grade_id === gradeId).map((grade) => <div key={grade.grade_id} className="admin-form-stack"><button type="button" onClick={() => { setEditingGrade(grade); setGradeName(grade.name); setYearStart(String(grade.admission_year_start ?? "")); setYearEnd(String(grade.admission_year_end ?? "")); }}>Editar Grade</button></div>)}

      {gradeId ? <section className="admin-form-stack" aria-labelledby="grade-succession-title">
        <div><p className="card-label">Sucessão institucional</p><h4 id="grade-succession-title">Grade de destino</h4></div>
        <p>Configure a próxima Grade do mesmo Curso. Criar e submeter não ativam a relação; a aprovação exige conta ativa e autorização institucional.</p>
        <form className="admin-form-stack" onSubmit={submitSuccession} aria-label="Sucessão de Grade">
          <label className="form-field"><span className="field-label">Grade origem</span><input value={grades.find((grade) => grade.grade_id === gradeId)?.name ?? ""} readOnly /></label>
           {editingSuccessionId ? <label className="form-field"><span className="field-label">Grade destino (identidade imutável)</span><input value={editingSuccessionTargetName} readOnly /></label> : <label className="form-field"><span className="field-label">Grade destino elegível</span><select value={successionTargetId} onChange={(event) => setSuccessionTargetId(event.target.value)} required disabled={successionOptions.length === 0}><option value="">Selecione</option>{successionOptions.map((option) => <option key={option.grade_id} value={option.grade_id}>{option.name} · {option.administrative_status}</option>)}</select></label>}
          <label className="form-field"><span className="field-label">Início da vigência (mm/aaaa)</span><input type="month" value={successionEffectiveFrom} onChange={(event) => setSuccessionEffectiveFrom(event.target.value)} required /></label>
          <label className="form-field"><span className="field-label">Fim da vigência (mm/aaaa, opcional)</span><input type="month" value={successionEffectiveTo} min={successionEffectiveFrom || undefined} onChange={(event) => setSuccessionEffectiveTo(event.target.value)} /></label>
          <label className="form-field"><span className="field-label">Referência institucional</span><input value={successionReference} onChange={(event) => setSuccessionReference(event.target.value)} required placeholder="Ex.: resolução sintética 2026" /></label>
           <button disabled={saving || (!editingSuccessionId && successionOptions.length === 0)}>{saving ? "Salvando..." : editingSuccessionId ? "Salvar configuração" : "Configurar sucessão"}</button>
           {editingSuccessionId ? <button type="button" onClick={() => { setEditingSuccessionId(null); setEditingSuccessionTargetName(""); setSuccessionTargetId(""); }}>Cancelar edição</button> : null}
        </form>
        {successionOptions.length === 0 ? <p role="status">Nenhuma Grade de destino elegível para esta origem.</p> : null}
          {successions.length > 0 ? <ul className="admin-account-list" aria-label="Sucessões da Grade">{successions.map((succession) => <li key={succession.succession_id}><div><strong>{succession.source_grade_name} → {succession.target_grade_name}</strong><span>Vigência: {monthLabel(succession.effective_from)} até {monthLabel(succession.effective_to)} · {successionStateLabel(succession)}</span></div><p>Referência: {succession.source_reference}</p><div className="admin-form-stack"><button type="button" onClick={() => editSuccession(succession)} disabled={saving || succession.state !== "PREPARATION"}>Editar configuração</button><button type="button" onClick={() => void loadSuccessionHistory(succession)}>Ver histórico</button><button type="button" onClick={() => void transitionSuccession(succession, "submit")} disabled={saving || succession.state !== "PREPARATION"}>Submeter</button>{succession.state === "SUBMITTED" && !hasPersistedApproval(succession) ? <button type="button" onClick={() => void transitionSuccession(succession, "approve")}>Aprovar sucessão</button> : null}<button type="button" onClick={() => void transitionSuccession(succession, "inactivate")} disabled={saving || succession.state !== "APPROVED" || succession.active !== true}>Inativar</button></div>{successionHistoryErrors[succession.succession_id] ? <p role="alert">Histórico indisponível: {successionHistoryErrors[succession.succession_id]}</p> : successionHistory[succession.succession_id] ? <div aria-label={`Histórico da sucessão ${succession.succession_id}`}><strong>Histórico de transições</strong>{successionHistory[succession.succession_id].length ? <ol>{successionHistory[succession.succession_id].map((event) => <li key={event.event_id}><span>{successionEventLabel(event)}</span>{event.event_type === "APPROVED" ? ` · ${event.previous_state ?? "—"} → ${event.new_state}` : ""} · v{event.state_version} · {new Date(event.occurred_at).toLocaleString("pt-BR")} · <span>{authorLabel(event.actor_user_id)}</span>{successionEventNote(event) ? <small> · {successionEventNote(event)}</small> : null}</li>)}</ol> : <p role="status">Nenhum evento de histórico disponível.</p>}</div> : null}</li>)}</ul> : <p role="status">Nenhuma sucessão configurada para esta Grade.</p>}
      </section> : null}

      {gradeId ? <>
        <form className="admin-form-stack" onSubmit={submitActivity} aria-label="AC estrutural">
          <label className="form-field"><span className="field-label">Nome da AC</span><input value={activityName} onChange={(event) => setActivityName(event.target.value)} required /></label>
          <label className="form-field"><span className="field-label">Descrição da AC (opcional)</span><textarea value={activityDescription} onChange={(event) => setActivityDescription(event.target.value)} /></label>
          <label className="form-field"><span className="field-label">Carga horária da AC</span><input type="number" min="0" max="10000" value={activityHours} onChange={(event) => setActivityHours(event.target.value)} required /></label>
          <button disabled={saving}>{saving ? "Criando..." : "Criar AC estrutural"}</button>
        </form>
        <h4>ACs desta Grade</h4>
        {activitiesLoading ? <p role="status">Carregando ACs...</p> : null}
        {!activitiesLoading && activities.length === 0 ? <p role="status">Nenhuma AC cadastrada nesta Grade.</p> : null}
        {activities.length > 0 ? <ul className="admin-account-list" aria-label="ACs da Grade">{activities.map((activity) => <li key={activity.activity_id}><div><strong>{activity.name}</strong><span>{activity.required_hours}h · {statusLabel(activity.state)} · estrutura v{activity.version}</span></div><p>Sem ações pedagógicas nesta área. O Professor delegado aprova a AC e configura suas versões.</p></li>)}</ul> : null}
      </> : null}
    </section>
  );
}
