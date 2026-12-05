"use client";

import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";

import {
  hasPersistedApproval,
  successionEventLabel,
  successionEventNote,
  successionStateLabel,
} from "../_components/gradeSuccessionPresentation";

type Course = { course_id: string; name: string; code: string; active: boolean };
type Grade = { grade_id: string; name: string; active: boolean; admission_year_start: number | null; admission_year_end: number | null; administrative_status: string; version: number };
type Succession = { succession_id: string; target_grade_id: string; source_grade_name: string; target_grade_name: string; effective_from: string; effective_to: string | null; source_reference: string; active: boolean; state: string; state_version: number; approved_by?: string | null; approved_at?: string | null; can_activate?: boolean };
type SuccessionEvent = { event_id: string; event_type: string; state_version: number; occurred_at: string; previous_state: string | null; new_state: string; actor_user_id: string | null; snapshot: Record<string, unknown> };

function monthLabel(value: string | null) {
  if (!value) return "em aberto";
  const match = value.match(/^(\d{4})-(\d{2})/);
  return match ? `${match[2]}/${match[1]}` : value;
}

function monthDate(value: string) {
  return value ? `${value}-01` : "";
}
function authorLabel(actorUserId: string | null | undefined) {
  const normalized = typeof actorUserId === "string" ? actorUserId.trim() : "";
  return normalized ? `Autor (ID institucional): ${normalized}` : "Autoria não disponível";
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { ...init, cache: "no-store" });
  const payload = await response.json().catch(() => null);
  const detail = payload && typeof payload === "object" && "detail" in payload ? (payload as { detail?: unknown }).detail : null;
  if (!response.ok) throw new Error(typeof detail === "string" ? detail : "Operação não autorizada ou indisponível.");
  return payload as T;
}

export function ValidatorGradeSuccessionPanel() {
  const [courses, setCourses] = useState<Course[]>([]);
  const [grades, setGrades] = useState<Grade[]>([]);
  const [courseId, setCourseId] = useState("");
  const [sourceGradeId, setSourceGradeId] = useState("");
  const [targetGradeId, setTargetGradeId] = useState("");
  const [successions, setSuccessions] = useState<Succession[]>([]);
  const [options, setOptions] = useState<Grade[]>([]);
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [effectiveTo, setEffectiveTo] = useState("");
  const [reference, setReference] = useState("");
  const [editingSuccessionId, setEditingSuccessionId] = useState<string | null>(null);
  const [editingTargetName, setEditingTargetName] = useState("");
  const [history, setHistory] = useState<Record<string, SuccessionEvent[]>>({});
  const [historyErrors, setHistoryErrors] = useState<Record<string, string>>({});
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);

  const sourceGrade = useMemo(() => grades.find((grade) => grade.grade_id === sourceGradeId), [grades, sourceGradeId]);

  useEffect(() => {
    void json<Course[]>("/sgi/api/academic/validators/me/courses")
      .then((loaded) => { setCourses(loaded); setCourseId(loaded[0]?.course_id ?? ""); })
      .catch((error) => setFeedback(error instanceof Error ? error.message : "Não foi possível carregar os Cursos delegados."));
  }, []);

  useEffect(() => {
    setGrades([]); setSourceGradeId(""); setSuccessions([]); setOptions([]); setHistory({}); setHistoryErrors({});
    if (!courseId) return;
    void json<Grade[]>(`/sgi/api/academic/validator-catalog/${courseId}/grades`)
      .then((loaded) => { setGrades(loaded); setSourceGradeId(loaded[0]?.grade_id ?? ""); })
      .catch((error) => setFeedback(error instanceof Error ? error.message : "Não foi possível carregar as Grades delegadas."));
  }, [courseId]);

  useEffect(() => {
    setSuccessions([]); setOptions([]); setTargetGradeId(""); setEditingSuccessionId(null); setHistory({}); setHistoryErrors({});
    if (!courseId || !sourceGradeId) return;
    const prefix = `/sgi/api/academic/validator-catalog/${courseId}/grades/${sourceGradeId}`;
    void Promise.all([
      json<Succession[]>(`${prefix}/successions`),
      json<Grade[]>(`${prefix}/succession-options`),
    ]).then(([loaded, loadedOptions]) => { setSuccessions(loaded); setOptions(loadedOptions); setTargetGradeId(loadedOptions[0]?.grade_id ?? ""); })
      .catch((error) => setFeedback(error instanceof Error ? error.message : "Não foi possível carregar a sucessão institucional."));
  }, [courseId, sourceGradeId]);

  async function create(event: FormEvent) {
    event.preventDefault();
    if (!courseId || !sourceGradeId || !targetGradeId || !effectiveFrom || !reference) return;
    setBusy(true); setFeedback("");
    try {
      const editing = editingSuccessionId ? successions.find((item) => item.succession_id === editingSuccessionId) : null;
      const saved = await json<Succession>(`/sgi/api/academic/validator-catalog/${courseId}/grades/${sourceGradeId}/successions${editing ? `/${editing.succession_id}` : ""}`, {
        method: editing ? "PUT" : "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ target_grade_id: targetGradeId, effective_from: monthDate(effectiveFrom), effective_to: monthDate(effectiveTo), source_reference: reference, ...(editing ? { expected_state_version: editing.state_version } : {}) }),
      });
      setSuccessions((current) => editing ? current.map((item) => item.succession_id === saved.succession_id ? saved : item) : [...current, saved]); if (!editing) setOptions((current) => current.filter((grade) => grade.grade_id !== targetGradeId)); setTargetGradeId(""); setReference(""); setEffectiveTo(""); setEditingSuccessionId(null); setEditingTargetName("");
      setFeedback(editing ? "Configuração da sucessão salva; a relação continua em preparação." : "Sucessão criada em preparação. Ainda não produz efeito institucional.");
    } catch (error) { setFeedback(error instanceof Error ? error.message : "Não foi possível criar a sucessão."); }
    finally { setBusy(false); }
  }

  function editSuccession(item: Succession) {
    if (item.state !== "PREPARATION") return;
    setEditingSuccessionId(item.succession_id); setEditingTargetName(item.target_grade_name); setTargetGradeId(item.target_grade_id); setEffectiveFrom(item.effective_from.slice(0, 7)); setEffectiveTo(item.effective_to?.slice(0, 7) ?? ""); setReference(item.source_reference); setFeedback("");
  }

  async function loadHistory(item: Succession) {
    setHistory((current) => { const next = { ...current }; delete next[item.succession_id]; return next; });
    setHistoryErrors((current) => { const next = { ...current }; delete next[item.succession_id]; return next; });
    try {
      const events = await json<SuccessionEvent[]>(`/sgi/api/academic/validator-catalog/${courseId}/grades/${sourceGradeId}/successions/${item.succession_id}/history`);
      setHistory((current) => ({ ...current, [item.succession_id]: events }));
    } catch (error) {
      const message = error instanceof Error ? error.message : "Não foi possível carregar o histórico.";
      setHistoryErrors((current) => ({ ...current, [item.succession_id]: message }));
      setFeedback(message);
    }
  }

  async function transition(item: Succession, action: "submit" | "approve" | "remove" | "inactivate") {
    const path = `/sgi/api/academic/validator-catalog/${courseId}/grades/${sourceGradeId}/successions/${item.succession_id}/${action}`;
    setBusy(true); setFeedback("");
    try {
      const updated = await json<Succession>(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ expected_state_version: item.state_version }) });
      setSuccessions((current) => current.map((candidate) => candidate.succession_id === updated.succession_id ? updated : candidate));
      setFeedback(action === "approve" ? "Sucessão aprovada e aguardando ativação material." : `Sucessão ${action === "submit" ? "submetida" : action === "remove" ? "removida logicamente" : "inativada"}.`);
    } catch (error) { setFeedback(error instanceof Error ? error.message : "A transição não foi concluída."); }
    finally { setBusy(false); }
  }

  async function activate(item: Succession) {
    const path = `/sgi/api/academic/validator-catalog/${courseId}/grades/${sourceGradeId}/successions/${item.succession_id}/activate`;
    setBusy(true); setFeedback("");
    try {
      const updated = await json<Succession>(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ expected_state_version: item.state_version }) });
      setSuccessions((current) => current.map((candidate) => candidate.succession_id === updated.succession_id ? updated : candidate));
      setFeedback("Sucessão ativada materialmente.");
    } catch (error) { setFeedback(error instanceof Error ? error.message : "A ativação material não foi concluída."); }
    finally { setBusy(false); }
  }

  return <section className="notice-card" aria-labelledby="validator-succession-title">
    <p className="card-label">Catálogo pedagógico por Curso</p>
    <h2 id="validator-succession-title">Sucessão institucional de Grades</h2>
    <p>Criação e submissão não ativam a relação. A aprovação registra a decisão e a ativação material é uma ação separada, exclusiva para autorização efetiva.</p>
    {feedback ? <p role="status" tabIndex={-1}>{feedback}</p> : null}
    <label className="form-field"><span className="field-label">Curso delegado</span><select value={courseId} onChange={(event) => setCourseId(event.target.value)}><option value="">Selecione</option>{courses.map((course) => <option key={course.course_id} value={course.course_id}>{course.code} · {course.name}</option>)}</select></label>
    {courseId ? <>
      <label className="form-field"><span className="field-label">Grade origem</span><select value={sourceGradeId} onChange={(event) => setSourceGradeId(event.target.value)}><option value="">Selecione</option>{grades.map((grade) => <option key={grade.grade_id} value={grade.grade_id}>{grade.name} · {grade.administrative_status}</option>)}</select></label>
      <form className="admin-form-stack" onSubmit={create} aria-label="Criar sucessão institucional">
        {editingSuccessionId ? <label className="form-field"><span className="field-label">Grade destino (identidade imutável)</span><input value={editingTargetName} readOnly /></label> : <label className="form-field"><span className="field-label">Grade destino elegível</span><select value={targetGradeId} onChange={(event) => setTargetGradeId(event.target.value)} required disabled={!options.length}><option value="">Selecione</option>{options.map((grade) => <option key={grade.grade_id} value={grade.grade_id}>{grade.name}</option>)}</select></label>}
        <label className="form-field"><span className="field-label">Início da vigência (mm/aaaa)</span><input type="month" value={effectiveFrom} onChange={(event) => setEffectiveFrom(event.target.value)} required /></label>
        <label className="form-field"><span className="field-label">Fim da vigência (mm/aaaa, opcional)</span><input type="month" value={effectiveTo} min={effectiveFrom || undefined} onChange={(event) => setEffectiveTo(event.target.value)} /></label>
        <label className="form-field"><span className="field-label">Referência institucional</span><input value={reference} onChange={(event) => setReference(event.target.value)} required /></label>
        <button disabled={busy || (!editingSuccessionId && !options.length)}>{busy ? "Salvando..." : editingSuccessionId ? "Salvar configuração" : "Criar sucessão"}</button>
        {editingSuccessionId ? <button type="button" onClick={() => { setEditingSuccessionId(null); setEditingTargetName(""); setTargetGradeId(""); }}>Cancelar edição</button> : null}
      </form>
      {sourceGrade ? <p>Vigência cadastrada da Grade: {sourceGrade.admission_year_start ?? "não informada"}{sourceGrade.admission_year_end ? `–${sourceGrade.admission_year_end}` : ""} (ano de ingresso; não é data formal).</p> : null}
      {successions.length ? <ul className="admin-account-list" aria-label="Sucessões institucionais">{successions.map((item) => <li key={item.succession_id}><div><strong>{item.source_grade_name} → {item.target_grade_name}</strong><span>{monthLabel(item.effective_from)} até {monthLabel(item.effective_to)} · {successionStateLabel(item)}</span></div><p>Referência: {item.source_reference}</p><div className="admin-form-stack"><button type="button" onClick={() => editSuccession(item)} disabled={busy || item.state !== "PREPARATION"}>Editar configuração</button><button type="button" onClick={() => void loadHistory(item)}>Ver histórico</button><button type="button" onClick={() => void transition(item, "submit")} disabled={busy || item.state !== "PREPARATION"}>Submeter</button>{item.state === "SUBMITTED" && !hasPersistedApproval(item) ? <button type="button" onClick={() => void transition(item, "approve")}>Aprovar</button> : null}{item.state === "SUBMITTED" && hasPersistedApproval(item) && item.active === false && item.can_activate === true ? <button type="button" onClick={() => void activate(item)} disabled={busy}>Ativar materialmente</button> : null}<button type="button" onClick={() => void transition(item, "remove")} disabled={busy || item.state !== "PREPARATION"}>Remover configuração</button><button type="button" onClick={() => void transition(item, "inactivate")} disabled={busy || item.state !== "APPROVED" || item.active !== true}>Inativar</button></div>{historyErrors[item.succession_id] ? <p role="alert">Histórico indisponível: {historyErrors[item.succession_id]}</p> : history[item.succession_id] ? <div aria-label={`Histórico da sucessão ${item.succession_id}`}><strong>Histórico de transições</strong>{history[item.succession_id].length ? <ol>{history[item.succession_id].map((event) => <li key={event.event_id}><span>{successionEventLabel(event)}</span>{event.event_type === "APPROVED" ? ` · ${event.previous_state ?? "—"} → ${event.new_state}` : ""} · v{event.state_version} · {new Date(event.occurred_at).toLocaleString("pt-BR")} · <span>{authorLabel(event.actor_user_id)}</span>{successionEventNote(event) ? <small> · {successionEventNote(event)}</small> : null}</li>)}</ol> : <p role="status">Nenhum evento de histórico disponível.</p>}</div> : null}</li>)}</ul> : <p role="status">Nenhuma sucessão configurada para esta Grade.</p>}
    </> : null}
  </section>;
}
