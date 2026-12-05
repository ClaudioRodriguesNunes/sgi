import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { StudentBindingPanel } from "./StudentBindingPanel";

function response(status: number, body: unknown) {
  return { ok: status >= 200 && status < 300, status, json: vi.fn().mockResolvedValue(body) };
}

const courses = [{ course_id: "course-1", name: "Curso", grades: [{ grade_id: "grade-1", name: "Grade 1", active: true }, { grade_id: "grade-2", name: "Grade 2", active: true }] }];

describe("StudentBindingPanel", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it("exibe derivação parcial e não oferece auto-confirmação", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(response(200, { binding_id: "b-1", enrollment_raw: "202600001", status: "PENDING_CONFIRMATION", derivation_status: "PARTIAL", derived_data: { year_two_digits_raw: "26" }, course_id: null, initial_grade_id: null, current_grade_id: null }))
      .mockResolvedValueOnce(response(200, courses))
      .mockResolvedValueOnce(response(200, []))
      .mockResolvedValueOnce(response(200, [])));
    render(<StudentBindingPanel />);
    expect(await screen.findByRole("heading", { name: /aguardando confirmação/i })).toBeInTheDocument();
    expect(screen.getByText(/interpretação parcial/i)).toBeInTheDocument();
    expect(screen.getByText(/você não pode confirmar o próprio vínculo/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /confirmar vínculo/i })).not.toBeInTheDocument();
  });

  it("envia somente a matrícula e acompanha solicitação, complemento e cancelamento", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(404, { detail: "Vínculo acadêmico não cadastrado." }))
      .mockResolvedValueOnce(response(200, courses))
      .mockResolvedValueOnce(response(200, []))
      .mockResolvedValueOnce(response(200, []))
      .mockResolvedValueOnce(response(201, { binding_id: "b-1", enrollment_raw: "202600001", status: "PENDING_CONFIRMATION", derivation_status: "INDETERMINATE", derived_data: {} }))
      .mockResolvedValueOnce(response(200, { binding_id: "b-1", enrollment_raw: "202600001", status: "CONFIRMED", derivation_status: "PARTIAL", derived_data: {}, course_id: "course-1", initial_grade_id: "grade-1", current_grade_id: "grade-1" }))
      .mockResolvedValueOnce(response(200, courses))
      .mockResolvedValueOnce(response(200, []))
      .mockResolvedValueOnce(response(200, [{ grade_id: "grade-2", name: "Grade 2" }]))
      .mockResolvedValueOnce(response(200, { request_id: "m-1", source_grade_id: "grade-1", target_grade_id: "grade-2", state: "NEEDS_INFORMATION", justification: "Justificativa", student_complement: null }))
      .mockResolvedValueOnce(response(200, { request_id: "m-1", source_grade_id: "grade-1", target_grade_id: "grade-2", state: "REQUESTED", justification: "Justificativa", student_complement: "Complemento" }))
      .mockResolvedValueOnce(response(200, { request_id: "m-1", source_grade_id: "grade-1", target_grade_id: "grade-2", state: "CANCELLED", justification: "Justificativa", student_complement: "Complemento" }));
    vi.stubGlobal("fetch", fetchMock);
    render(<StudentBindingPanel />);
    await screen.findByRole("heading", { name: /informe sua matrícula/i });
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Matrícula"), "202600001");
    await user.click(screen.getByRole("button", { name: /registrar matrícula/i }));
    await waitFor(() => expect(screen.getByText(/matrícula registrada/i)).toBeInTheDocument());
    const post = fetchMock.mock.calls[4];
    expect(JSON.parse(post[1].body)).toEqual({ enrollment: "202600001" });
    await user.click(screen.getByRole("button", { name: /atualizar estado/i }));
    await screen.findByRole("heading", { name: /vínculo confirmado/i });
    await user.selectOptions(screen.getByLabelText(/grade destino disponível/i), "grade-2");
    await user.type(screen.getByLabelText("Justificativa"), "Justificativa");
    await user.click(screen.getByRole("button", { name: /solicitar migração/i }));
    expect(await screen.findByRole("heading", { name: /aguardando complemento/i })).toBeInTheDocument();
    await user.type(screen.getByLabelText(/complemento solicitado/i), "Complemento");
    await user.click(screen.getByRole("button", { name: /enviar complemento/i }));
    expect(await screen.findByRole("heading", { name: /solicitada/i })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /cancelar solicitação/i }));
    expect(await screen.findByRole("heading", { name: /cancelada/i })).toBeInTheDocument();
  });

  it("recupera a lista própria depois de perder o armazenamento local e permite selecionar uma solicitação", async () => {
    window.localStorage.clear();
    const ownMigrations = [
      { request_id: "m-old", source_grade_id: "grade-1", target_grade_id: "grade-2", state: "REJECTED", justification: "Antiga", student_complement: null, decision_justification: "Não aprovada." },
      { request_id: "m-new", source_grade_id: "grade-1", target_grade_id: "grade-2", state: "NEEDS_INFORMATION", justification: "Atual", student_complement: null, decision_justification: "Informe o ato." },
    ];
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(response(200, { binding_id: "b-1", enrollment_raw: "202600001", status: "CONFIRMED", derivation_status: "PARTIAL", derived_data: {}, course_id: "course-1", initial_grade_id: "grade-1", current_grade_id: "grade-1" }))
      .mockResolvedValueOnce(response(200, courses))
      .mockResolvedValueOnce(response(200, ownMigrations))
      .mockResolvedValueOnce(response(200, [{ grade_id: "grade-2", name: "Grade 2" }])));
    render(<StudentBindingPanel />);
    expect(await screen.findByRole("heading", { name: /aguardando complemento/i })).toBeInTheDocument();
    expect(screen.getByText("Atual")).toBeInTheDocument();
    await userEvent.setup().selectOptions(screen.getByLabelText("Solicitações anteriores"), "m-old");
    expect(await screen.findByRole("heading", { name: /rejeitada/i })).toBeInTheDocument();
  });

  it("preserva erro HTTP de elegibilidade em vez de convertê-lo em lista vazia", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(response(200, { binding_id: "b-1", enrollment_raw: "202600001", status: "CONFIRMED", derivation_status: "PARTIAL", derived_data: {}, course_id: "course-1", initial_grade_id: "grade-1", current_grade_id: "grade-1" }))
      .mockResolvedValueOnce(response(200, courses))
      .mockResolvedValueOnce(response(200, []))
      .mockResolvedValueOnce(response(502, { detail: { message: "Backend indisponível." } })));
    render(<StudentBindingPanel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Backend indisponível.");
    expect(screen.queryByText("Não existe uma nova grade disponível para migração neste momento.")).not.toBeInTheDocument();
  });
});
