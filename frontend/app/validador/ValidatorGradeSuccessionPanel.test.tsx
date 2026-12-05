import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ValidatorGradeSuccessionPanel } from "./ValidatorGradeSuccessionPanel";

function jsonResponse(status: number, body: unknown) {
  return { ok: status >= 200 && status < 300, status, json: vi.fn().mockResolvedValue(body) };
}

describe("ValidatorGradeSuccessionPanel", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("carrega por same-origin, edita PREPARATION e apresenta histórico somente leitura", async () => {
    const user = userEvent.setup();
    const succession = {
      succession_id: "succession-1", target_grade_id: "grade-2", source_grade_name: "Grade 2026",
      target_grade_name: "Grade 2027", effective_from: "2026-01-01", effective_to: null,
      source_reference: "Referência inicial", active: false, state: "PREPARATION", state_version: 1,
    };
    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/validators/me/courses")) return Promise.resolve(jsonResponse(200, [{ course_id: "course-1", code: "CC", name: "Computação", active: true }]));
      if (url.endsWith("/course-1/grades")) return Promise.resolve(jsonResponse(200, [{ grade_id: "grade-1", name: "Grade 2026", active: true, admission_year_start: 2026, admission_year_end: null, administrative_status: "ACTIVE", version: 1 }]));
      if (url.endsWith("/grades/grade-1/successions")) return Promise.resolve(jsonResponse(200, [succession]));
      if (url.endsWith("/succession-options")) return Promise.resolve(jsonResponse(200, []));
       if (url.endsWith("/history")) return Promise.resolve(jsonResponse(200, [
         { event_id: "event-1", event_type: "CREATED", state_version: 1, occurred_at: "2026-01-01T12:00:00Z", previous_state: null, new_state: "PREPARATION", actor_user_id: "admin-1", snapshot: {} },
         { event_id: "event-2", event_type: "SUBMITTED", state_version: 2, occurred_at: "2026-01-02T12:00:00Z", previous_state: "PREPARATION", new_state: "SUBMITTED", actor_user_id: "validator-1", snapshot: {} },
         { event_id: "event-3", event_type: "APPROVED", state_version: 3, occurred_at: "2026-01-03T12:00:00Z", previous_state: "SUBMITTED", new_state: "SUBMITTED", actor_user_id: "validator-2", snapshot: { transition: "APPROVE", active: false } },
         { event_id: "event-4", event_type: "APPROVED", state_version: 4, occurred_at: "2026-01-04T12:00:00Z", previous_state: "SUBMITTED", new_state: "APPROVED", actor_user_id: "validator-3", snapshot: { transition: "ACTIVATE", active: true } },
       ]));
      if (init?.method === "PUT") return Promise.resolve(jsonResponse(200, { ...succession, source_reference: "Referência corrigida", state_version: 2 }));
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorGradeSuccessionPanel />);
    expect(await screen.findByText(/grade 2026 → grade 2027/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Editar configuração" }));
    const reference = screen.getByLabelText("Referência institucional");
    await user.clear(reference);
    await user.type(reference, "Referência corrigida");
    await user.click(screen.getByRole("button", { name: "Salvar configuração" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/validator-catalog/course-1/grades/grade-1/successions/succession-1",
      expect.objectContaining({ method: "PUT", body: expect.stringContaining('"expected_state_version":1') }),
    ));

    await user.click(screen.getByRole("button", { name: "Ver histórico" }));
     const history = screen.getByLabelText("Histórico da sucessão succession-1");
      expect(history).toHaveTextContent(/created · v1/i);
      expect(history).toHaveTextContent(/aprovação · submitted → submitted · v3/i);
      expect(history).toHaveTextContent(/ativação · submitted → approved · v4/i);
     expect(history).toHaveTextContent("Autor (ID institucional): admin-1");
     expect(history).toHaveTextContent("Autor (ID institucional): validator-1");
      expect(history).toHaveTextContent("Autor (ID institucional): validator-2");
      expect(history).toHaveTextContent("Autor (ID institucional): validator-3");
      expect(history.querySelectorAll("li")).toHaveLength(4);
     expect(history.querySelectorAll("button")).toHaveLength(0);
    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/validator-catalog/course-1/grades/grade-1/successions/succession-1/history",
      expect.objectContaining({ cache: "no-store" }),
    );
   });

  it("limpa histórico anterior quando a nova consulta retorna 403", async () => {
    const user = userEvent.setup();
    const succession = {
      succession_id: "succession-1", target_grade_id: "grade-2", source_grade_name: "Grade 2026",
      target_grade_name: "Grade 2027", effective_from: "2026-01-01", effective_to: null,
      source_reference: "Referência", active: false, state: "PREPARATION", state_version: 1,
    };
    let historyCalls = 0;
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      const url = String(input);
      if (url.endsWith("/validators/me/courses")) return Promise.resolve(jsonResponse(200, [{ course_id: "course-1", code: "CC", name: "Computação", active: true }]));
      if (url.endsWith("/course-1/grades")) return Promise.resolve(jsonResponse(200, [{ grade_id: "grade-1", name: "Grade 2026", active: true, admission_year_start: 2026, admission_year_end: null, administrative_status: "ACTIVE", version: 1 }]));
      if (url.endsWith("/grades/grade-1/successions")) return Promise.resolve(jsonResponse(200, [succession]));
      if (url.endsWith("/succession-options")) return Promise.resolve(jsonResponse(200, []));
      if (url.endsWith("/history")) {
        historyCalls += 1;
        return Promise.resolve(historyCalls === 1 ? jsonResponse(200, [{ event_id: "event-1", event_type: "CREATED", state_version: 1, occurred_at: "2026-01-01T12:00:00Z", actor_user_id: "admin-1", snapshot: {} }]) : jsonResponse(403, { detail: "Acesso negado." }));
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorGradeSuccessionPanel />);
    await screen.findByText(/grade 2026 → grade 2027/i);
    const historyButton = screen.getByRole("button", { name: "Ver histórico" });
    await user.click(historyButton);
    expect(await screen.findByText("Autor (ID institucional): admin-1")).toBeInTheDocument();
    await user.click(historyButton);
    expect(await screen.findByText("Histórico indisponível: Acesso negado.")).toBeInTheDocument();
    expect(screen.queryByText("Autor (ID institucional): admin-1")).not.toBeInTheDocument();
  });

  it("separa aprovação persistida de ativação material e usa a versão corrente", async () => {
    const user = userEvent.setup();
    let succession: {
      succession_id: string; target_grade_id: string; source_grade_name: string; target_grade_name: string;
      effective_from: string; effective_to: string | null; source_reference: string; active: boolean;
      state: string; state_version: number; approved_by: string | null; approved_at: string | null; can_activate: boolean;
    } = {
      succession_id: "succession-1", target_grade_id: "grade-2", source_grade_name: "Grade 2026",
      target_grade_name: "Grade 2027", effective_from: "2026-01-01", effective_to: null,
      source_reference: "Referência", active: false, state: "SUBMITTED", state_version: 2,
      approved_by: null, approved_at: null, can_activate: true,
    };
    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/validators/me/courses")) return Promise.resolve(jsonResponse(200, [{ course_id: "course-1", code: "CC", name: "Computação", active: true }]));
      if (url.endsWith("/course-1/grades")) return Promise.resolve(jsonResponse(200, [{ grade_id: "grade-1", name: "Grade 2026", active: true, admission_year_start: 2026, admission_year_end: null, administrative_status: "ACTIVE", version: 1 }]));
      if (url.endsWith("/grades/grade-1/successions")) return Promise.resolve(jsonResponse(200, [succession]));
      if (url.endsWith("/succession-options")) return Promise.resolve(jsonResponse(200, []));
      if (url.endsWith("/approve") && init?.method === "POST") {
        succession = { ...succession, state_version: 3, approved_by: "validator-1", approved_at: "2026-01-03T12:00:00Z" };
        return Promise.resolve(jsonResponse(200, succession));
      }
      if (url.endsWith("/activate") && init?.method === "POST") {
        succession = { ...succession, state: "APPROVED", active: true, state_version: 4 };
        return Promise.resolve(jsonResponse(200, succession));
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorGradeSuccessionPanel />);
    expect(await screen.findByText(/aguardando aprovação/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ativar materialmente" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Aprovar" }));
    expect(await screen.findByText("Sucessão aprovada e aguardando ativação material.")).toBeInTheDocument();
    expect(screen.getByText(/aprovada, aguardando ativação/i)).toBeInTheDocument();
    expect(screen.queryByText(/ativada materialmente/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Aprovar" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ativar materialmente" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Ativar materialmente" }));
    expect(await screen.findByText("Sucessão ativada materialmente.")).toBeInTheDocument();
    expect(screen.getByText(/Ativada/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ativar materialmente" })).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/validator-catalog/course-1/grades/grade-1/successions/succession-1/activate",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ expected_state_version: 3 }) }),
    );
  });

  it("não oferece ativação sem autorização efetiva nem classifica histórico insuficiente", async () => {
    const user = userEvent.setup();
    const succession = {
      succession_id: "succession-1", target_grade_id: "grade-2", source_grade_name: "Grade 2026",
      target_grade_name: "Grade 2027", effective_from: "2026-01-01", effective_to: null,
      source_reference: "Referência", active: false, state: "SUBMITTED", state_version: 3,
      approved_by: "validator-1", approved_at: "2026-01-03T12:00:00Z", can_activate: false,
    };
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      const url = String(input);
      if (url.endsWith("/validators/me/courses")) return Promise.resolve(jsonResponse(200, [{ course_id: "course-1", code: "CC", name: "Computação", active: true }]));
      if (url.endsWith("/course-1/grades")) return Promise.resolve(jsonResponse(200, [{ grade_id: "grade-1", name: "Grade 2026", active: true, admission_year_start: 2026, admission_year_end: null, administrative_status: "ACTIVE", version: 1 }]));
      if (url.endsWith("/grades/grade-1/successions")) return Promise.resolve(jsonResponse(200, [succession]));
      if (url.endsWith("/succession-options")) return Promise.resolve(jsonResponse(200, []));
      if (url.endsWith("/history")) return Promise.resolve(jsonResponse(200, [{ event_id: "event-1", event_type: "APPROVED", state_version: 3, occurred_at: "2026-01-03T12:00:00Z", previous_state: "SUBMITTED", new_state: "SUBMITTED", actor_user_id: "validator-1", snapshot: {} }]));
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorGradeSuccessionPanel />);
    expect(await screen.findByText(/aprovada, aguardando ativação/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Aprovar" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ativar materialmente" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Ver histórico" }));
    expect(await screen.findByText(/APPROVED · natureza não determinada/i)).toBeInTheDocument();
    expect(screen.getByText(/Natureza não determinada pelos dados históricos disponíveis/i)).toBeInTheDocument();
  });
});
