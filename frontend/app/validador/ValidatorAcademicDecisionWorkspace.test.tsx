import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ValidatorAcademicDecisionWorkspace } from "./ValidatorAcademicDecisionWorkspace";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

const binding = {
  binding_id: "binding-1",
  enrollment_raw: "MAT-SYNTH-01",
  status: "PENDING_CONFIRMATION",
  derivation_status: "PARTIAL",
  derivation_rule: "prefixo sintético",
  derived_data: { admission_year: 2026, semester: 1 },
  course_id: "course-a",
  initial_grade_id: null,
  current_grade_id: null,
  rejection_reason: null,
  state_version: 1,
};

const migration = {
  request_id: "migration-1",
  binding_id: "binding-confirmed",
  course_id: "course-a",
  source_grade_id: "grade-a",
  target_grade_id: "grade-b",
  state: "NEEDS_INFORMATION",
  justification: "Justificativa sintética.",
  student_complement: null,
  requested_at: "2026-10-24T12:00:00Z",
  decision_justification: null,
  state_version: 2,
};

const submission = {
  submission_id: "submission-1",
  student_user_id: "student-synthetic",
  binding_id: "binding-confirmed",
  course_id: "course-a",
  grade_id: "grade-a",
  activity_id: "activity-a",
  activity_version_id: "activity-version-a",
  form_data: { declared_hours: 10, reference_semester: "2026.1" },
  observations: "Observação sintética.",
  status: "APPROVED",
  state_version: 3,
  submitted_at: "2026-10-24T12:00:00Z",
  decided_at: "2026-10-24T12:10:00Z",
  recognized_hours: 10,
  decision_reason: "Aprovada.",
};

describe("ValidatorAcademicDecisionWorkspace", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("expõe loading acessível enquanto as superfícies carregam", () => {
    vi.stubGlobal("fetch", vi.fn().mockReturnValue(new Promise(() => undefined)));
    render(<ValidatorAcademicDecisionWorkspace />);

    expect(screen.getByText("Carregando pendências de vínculo...")).toHaveAttribute("role", "status");
    expect(screen.getByText("Carregando solicitações de migração...")).toHaveAttribute("role", "status");
    expect(screen.getByText("Carregando Submissões...")).toHaveAttribute("role", "status");
  });

  it("usa opções do Curso delegado, registra decisão e bloqueia edição final V25", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.endsWith("/validators/bindings")) return Promise.resolve(jsonResponse(200, [binding]));
      if (path.endsWith("/validators/me/courses")) return Promise.resolve(jsonResponse(200, [{ course_id: "course-a", name: "Curso delegado", code: "CD", active: true }]));
      if (path.endsWith("/academic/admin/rule-version-contexts")) return Promise.resolve(jsonResponse(200, [{ course_id: "course-a", name: "Curso delegado", code: "CD", active: true, grades: [{ grade_id: "grade-a", name: "Grade autorizada", active: true }] }]));
      if (path.endsWith("/validators/migrations")) return Promise.resolve(jsonResponse(200, [migration]));
      if (path.endsWith("/validator-submissions")) return Promise.resolve(jsonResponse(200, [submission]));
      if (path.includes("/validator-submissions/submission-1/evidence")) return Promise.resolve(jsonResponse(200, []));
      if (path.includes("/validator-submissions/submission-1/timeline")) return Promise.resolve(jsonResponse(200, []));
      if (path.includes("/validator-submissions/submission-1/snapshots")) return Promise.resolve(jsonResponse(200, [{ snapshot_id: "snapshot-1", outcome: "APPROVED", recognized_hours: 10, decided_at: "2026-10-24T12:10:00Z" }]));
      if (path.includes("/validator-submissions/submission-1/complement-requests")) return Promise.resolve(jsonResponse(200, [{ request_id: "request-1", requested_at: "2026-10-24T12:05:00Z", requested_form_fields: ["institution"], request_evidence: true, request_observations: false, instruction: "Corrija a instituição.", round_number: 1, response_id: "response-1", responded_at: "2026-10-24T12:08:00Z", response_form_data: { institution: "UFF atualizada" }, response_observations: null, response_evidence_id: "evidence-2" }]));
      if (path.endsWith("/validator-submissions/submission-1")) return Promise.resolve(jsonResponse(200, submission));
      if (path.endsWith("/bindings/binding-1/decision")) return Promise.resolve(jsonResponse(200, { ...binding, status: "CONFIRMED", initial_grade_id: "grade-a", current_grade_id: "grade-a", state_version: 2 }));
      return Promise.resolve(jsonResponse(404, { detail: { code: "RESOURCE_NOT_FOUND", message: "Não encontrado." } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorAcademicDecisionWorkspace />);

    expect(await screen.findByText("MAT-SYNTH-01")).toBeInTheDocument();
    expect(await screen.findByText("Decisão final imutável. Edição, nova decisão e sobrescrita de snapshot não são oferecidas.")).toBeInTheDocument();
    expect(await screen.findByText("Histórico estruturado de complementações")).toBeInTheDocument();
    expect(await screen.findByText(/Rodada 1/)).toBeInTheDocument();
    expect(screen.getAllByRole("option").some((option) => option.textContent === "Grade autorizada")).toBe(true);

    await user.click(screen.getByRole("button", { name: "Confirmar vínculo" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/validators/bindings/binding-1/decision",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ decision: "CONFIRMED", course_id: "course-a", initial_grade_id: "grade-a", current_grade_id: "grade-a" }) }),
    ));
  });

  it("exibe pendência sem Curso e mantém Curso/Grade limitados ao escopo", async () => {
    const indeterminateBinding = {
      ...binding,
      enrollment_raw: "MAT-SEM-LAYOUT",
      derivation_status: "INDETERMINATE",
      course_id: null,
      initial_grade_id: null,
      current_grade_id: null,
    };
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const path = String(input);
      if (path.endsWith("/validators/bindings")) return Promise.resolve(jsonResponse(200, [indeterminateBinding]));
      if (path.endsWith("/validators/me/courses")) return Promise.resolve(jsonResponse(200, [{ course_id: "course-a", name: "Curso delegado", code: "CD", active: true }]));
      if (path.endsWith("/academic/admin/rule-version-contexts")) return Promise.resolve(jsonResponse(200, [
        { course_id: "course-a", name: "Curso delegado", code: "CD", active: true, grades: [{ grade_id: "grade-a", name: "Grade autorizada", active: true }] },
        { course_id: "course-b", name: "Curso fora do escopo", code: "CF", active: true, grades: [{ grade_id: "grade-b", name: "Grade fora do escopo", active: true }] },
      ]));
      if (path.endsWith("/validators/migrations")) return Promise.resolve(jsonResponse(200, []));
      if (path.endsWith("/validator-submissions")) return Promise.resolve(jsonResponse(200, []));
      return Promise.resolve(jsonResponse(404, { detail: { code: "RESOURCE_NOT_FOUND", message: "Não encontrado." } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorAcademicDecisionWorkspace />);

    expect(await screen.findByText("MAT-SEM-LAYOUT")).toBeInTheDocument();
    const optionTexts = screen.getAllByRole("option").map((option) => option.textContent);
    expect(optionTexts).toContain("Curso delegado · CD");
    expect(optionTexts).toContain("Grade autorizada");
    expect(optionTexts).not.toContain("Curso fora do escopo · CF");
    expect(optionTexts).not.toContain("Grade fora do escopo");
  });

  it("monta uma solicitação de complementação com itens específicos e orientação obrigatória", async () => {
    const user = userEvent.setup();
    const reviewSubmission = {
      ...submission,
      status: "UNDER_REVIEW",
      form_data: { declared_hours: 10, institution: "UFF", proof_type: "Certificado" },
      decided_at: null,
    };
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.endsWith("/validators/bindings")) return Promise.resolve(jsonResponse(200, []));
      if (path.endsWith("/validators/me/courses")) return Promise.resolve(jsonResponse(200, []));
      if (path.endsWith("/academic/admin/rule-version-contexts")) return Promise.resolve(jsonResponse(200, []));
      if (path.endsWith("/validators/migrations")) return Promise.resolve(jsonResponse(200, []));
      if (path.endsWith("/validator-submissions")) return Promise.resolve(jsonResponse(200, [reviewSubmission]));
      if (path.includes("/validator-submissions/submission-1/evidence")) return Promise.resolve(jsonResponse(200, []));
      if (path.includes("/validator-submissions/submission-1/timeline")) return Promise.resolve(jsonResponse(200, []));
      if (path.includes("/validator-submissions/submission-1/snapshots")) return Promise.resolve(jsonResponse(200, []));
      if (path.endsWith("/request-information")) return Promise.resolve(jsonResponse(200, { ...reviewSubmission, status: "NEEDS_INFORMATION" }));
      if (path.endsWith("/validator-submissions/submission-1")) return Promise.resolve(jsonResponse(200, reviewSubmission));
      return Promise.resolve(jsonResponse(404, { detail: { code: "RESOURCE_NOT_FOUND", message: "Não encontrado." } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ValidatorAcademicDecisionWorkspace />);
    const openButton = await screen.findByRole("button", { name: /Abrir submission-1/i });
    await user.click(openButton);
    expect(await screen.findByText("Corrigir instituição ou projeto responsável")).toBeInTheDocument();
    const checkboxes = screen.getAllByRole("checkbox");
    await user.click(checkboxes[1]);
    await user.click(checkboxes[3]);
    await user.type(screen.getByLabelText(/Orientação para o aluno/i), "Corrija a instituição e envie um certificado legível.");
    await user.click(screen.getByRole("button", { name: /solicitar complementação/i }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/validator-submissions/submission-1/request-information",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ requested_form_fields: ["institution"], request_evidence: true, request_observations: false, instruction: "Corrija a instituição e envie um certificado legível." }),
      }),
    ));
  });
});
