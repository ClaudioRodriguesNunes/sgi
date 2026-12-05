import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AcademicOperationalReports } from "./AcademicOperationalReports";

function jsonResponse(status: number, body: unknown) {
  return { ok: status >= 200 && status < 300, status, json: vi.fn().mockResolvedValue(body) };
}

const empty = {
  items: [], page: { page_size: 25, has_more: false, next_cursor: null },
  query_definition: { report_type: "PENDING_VALIDATION", reference_at: "2026-10-09T12:00:00Z" },
  metric: { name: "PAGE_ITEMS", unit: "CERTIFICATES", value: 0 },
};

describe("AcademicOperationalReports OV2-06", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("exige curso autorizado e distingue aluno abaixo da carga de cálculo inconclusivo", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") return Promise.resolve(jsonResponse(200, { can_view: true, can_export: false, can_reprocess: false }));
      if (url === "/sgi/api/academic/validators/me/courses") return Promise.resolve(jsonResponse(200, [{ course_id: "course-1", code: "CC", name: "Computação", active: true }]));
      if (url.includes("pending-validation")) return Promise.resolve(jsonResponse(200, empty));
      if (url.includes("low-workload-students")) return Promise.resolve(jsonResponse(200, {
        items: [
          {
            student: { user_id: "student-1", name: "Ana", enrollment: "2026001" },
            course: { course_id: "course-1", code: "CC", name: "Computação" },
            grade: { grade_id: "grade-1", name: "Grade 2026" },
            target_rule: { version_id: "rule-1", version_number: 1, checksum: "a".repeat(64) },
            criterion: { minimum_required_hours: 40, missing_hours: 30 },
            totals: { declared_hours: 20, calculated_hours: 15, approved_hours: 10 },
            classification: "BELOW_EXPECTED",
          },
          {
            student: { user_id: "student-2", name: "Bia", enrollment: "2026002" },
            course: { course_id: "course-1", code: "CC", name: "Computação" },
            grade: { grade_id: "grade-1", name: "Grade 2026" },
            target_rule: null,
            criterion: { minimum_required_hours: null, missing_hours: null },
            totals: { declared_hours: 0, calculated_hours: null, approved_hours: 0 },
            classification: "INCONCLUSIVE",
          },
        ],
        page: { page_size: 25, has_more: false, next_cursor: null },
        query_definition: { report_type: "LOW_WORKLOAD_STUDENTS", reference_at: "2026-10-09T12:00:00Z" },
      }));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicOperationalReports mode="operational" courseSource="/sgi/api/academic/validators/me/courses" />);

    await user.click(await screen.findByRole("button", { name: "Alunos abaixo da carga" }));
    expect(screen.getByText(/selecione um curso autorizado/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("low-workload-students"))).toBe(false);
    await user.selectOptions(await screen.findByLabelText("Curso autorizado"), "course-1");

    expect(await screen.findByText("Faltam 30 h")).toBeInTheDocument();
    expect(screen.getByText("Cálculo inconclusivo")).toBeInTheDocument();
    expect(screen.getAllByText("Horas declaradas").length).toBe(2);
    expect(screen.queryByText(/\[object Object\]/)).not.toBeInTheDocument();
  });

  it("expõe erro com retry focável e pagina a chave consolidada por cursor", async () => {
    const user = userEvent.setup();
    let attempts = 0;
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") return Promise.resolve(jsonResponse(200, { can_view: true, can_export: false, can_reprocess: false }));
      if (url === "/sgi/api/academic/courses") return Promise.resolve(jsonResponse(200, [{ course_id: "course-1", code: "CC", name: "Computação", active: true }]));
      if (url.includes("pending-validation")) return Promise.resolve(jsonResponse(200, empty));
      if (url.includes("hours-by-category")) {
        attempts += 1;
        if (attempts === 1) return Promise.resolve(jsonResponse(503, { detail: { message: "Consulta temporariamente indisponível." } }));
        return Promise.resolve(jsonResponse(200, {
          items: [{
            group_key: { course_id: "course-1", grade_id: "grade-1", rule_version_id: "rule-1", category_id: "cat-1", subcategory_id: null },
            category: { category_id: "cat-1", name: "Pesquisa" }, subcategory: null,
            grade: { grade_id: "grade-1", name: "Grade 2026" }, rule_snapshot: { version_number: 1 },
            classification_status: "UNCHANGED", calculation_status: "COMPLETE",
            totals: { declared_hours: 20, calculated_hours: 15, approved_hours: 10 }, contributions_count: 2,
          }],
          page: { page_size: 25, has_more: true, next_cursor: "opaque-cursor" },
          query_definition: { report_type: "HOURS_BY_CATEGORY", reference_at: "2026-10-09T12:00:00Z" },
        }));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicOperationalReports mode="operational" />);
    await user.click(await screen.findByRole("button", { name: "Horas por categoria" }));
    await user.selectOptions(await screen.findByLabelText("Curso autorizado"), "course-1");
    const retry = await screen.findByRole("button", { name: "Tentar novamente" });
    await waitFor(() => expect(retry).toHaveFocus());
    await user.click(retry);
    expect(await screen.findByText("Pesquisa")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Próxima página" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url).includes("cursor=opaque-cursor"))).toBe(true));
  });

  it("condiciona exportação à capacidade e anuncia a tarefa criada", async () => {
    const user = userEvent.setup();
    const task = {
      task_id: "task-safe-1", task_type: "GENERATE_REPORT_CSV", status: "PENDING",
      cancellable: true, reprocessable: false, progress: null, result: null,
    };
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/reports/capabilities") return Promise.resolve(jsonResponse(200, { can_view: true, can_export: true, can_reprocess: true }));
      if (url === "/sgi/api/academic/courses") return Promise.resolve(jsonResponse(200, []));
      if (url.includes("pending-validation") && (!init?.method || init.method === "GET")) return Promise.resolve(jsonResponse(200, empty));
      if (url === "/sgi/api/academic/reports/exports") return Promise.resolve(jsonResponse(202, { task }));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: () => "idempotency-1234" });
    render(<AcademicOperationalReports mode="operational" />);

    const exportButton = await screen.findByRole("button", { name: "Exportar CSV" });
    await user.click(exportButton);

    expect(await screen.findByRole("status", { name: "" })).toHaveTextContent("Aguardando processamento");
    expect(screen.getByText(/task-safe-1/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancelar tarefa" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/academic/reports/exports",
      expect.objectContaining({ method: "POST", headers: expect.objectContaining({ "idempotency-key": "idempotency-1234" }) }),
    );
  });

  it("não oferece reprocessamento quando falta a capacidade funcional", async () => {
    const user = userEvent.setup();
    const task = {
      task_id: "task-safe-2", task_type: "GENERATE_REPORT_CSV", status: "FAILED_FINAL",
      failure_recoverable: true, cancellable: false, reprocessable: true, progress: null, result: null,
    };
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/reports/capabilities") return Promise.resolve(jsonResponse(200, { can_view: true, can_export: true, can_reprocess: false }));
      if (url === "/sgi/api/academic/courses") return Promise.resolve(jsonResponse(200, []));
      if (url.includes("pending-validation") && (!init?.method || init.method === "GET")) return Promise.resolve(jsonResponse(200, empty));
      if (url === "/sgi/api/academic/reports/exports") return Promise.resolve(jsonResponse(202, { task }));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: () => "idempotency-5678" });
    render(<AcademicOperationalReports mode="operational" />);

    await user.click(await screen.findByRole("button", { name: "Exportar CSV" }));

    expect(await screen.findByText("Falha recuperável após as tentativas automáticas")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reprocessar tarefa" })).not.toBeInTheDocument();
  });

  it("abre o relatório indicado pelo drill-down em uma tela humana", async () => {
    window.history.replaceState({}, "", "/sgi/validador?report=hours-by-category&course_id=course-1");
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") return Promise.resolve(jsonResponse(200, { can_view: true, can_export: false, can_reprocess: false }));
      if (url === "/sgi/api/academic/validators/me/courses") return Promise.resolve(jsonResponse(200, [{ course_id: "course-1", code: "CC", name: "Computação", active: true }]));
      if (url.includes("pending-validation")) return Promise.resolve(jsonResponse(200, empty));
      if (url.includes("hours-by-category")) return Promise.resolve(jsonResponse(200, empty));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicOperationalReports mode="operational" courseSource="/sgi/api/academic/validators/me/courses" />);

    expect(await screen.findByRole("button", { name: "Horas por categoria" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(screen.getByLabelText("Curso autorizado")).toHaveValue("course-1"));
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("hours-by-category"))).toBe(true);
  });

  it("não apresenta relatório nem exportação sem capacidade efetiva", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/reports/capabilities") {
        return Promise.resolve(jsonResponse(200, { can_view: false, can_export: false, can_reprocess: false }));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicOperationalReports mode="operational" />);

    expect(await screen.findByText(/relatórios indisponíveis para a autorização efetiva/i)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: /exportar/i })).not.toBeInTheDocument();
  });

  it("mantém snapshot próprio do aluno e não oferece exportação", async () => {
    const user = userEvent.setup();
    const task = {
      task_id: "student-task-1", task_type: "GENERATE_REPORT_SNAPSHOT", status: "PENDING",
      cancellable: true, reprocessable: false, progress: null, result: null,
    };
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/reports/capabilities") return Promise.resolve(jsonResponse(200, { can_view: true, can_export: false, can_reprocess: false }));
      if (url === "/sgi/api/auth/me") return Promise.resolve(jsonResponse(200, { user_id: "student-1" }));
      if (url === "/sgi/api/academic/profile") return Promise.resolve(jsonResponse(200, { course_id: "course-1" }));
      if (url.includes("/academic/reports/me/hours")) return Promise.resolve(jsonResponse(200, empty));
      if (url === "/sgi/api/academic/reports/jobs" && init?.method === "POST") return Promise.resolve(jsonResponse(202, { task }));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: () => "student-idempotency-1" });

    render(<AcademicOperationalReports mode="student" />);
    expect(await screen.findByRole("button", { name: "Gerar snapshot das minhas horas" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Exportar CSV" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Gerar snapshot das minhas horas" }));

    expect(await screen.findByText(/student-task-1/)).toBeInTheDocument();
    const snapshotCall = fetchMock.mock.calls.find(([url, init]) => url === "/sgi/api/academic/reports/jobs" && init?.method === "POST");
    expect(JSON.parse(String(snapshotCall?.[1]?.body))).toEqual({
      report_type: "STUDENT_HOURS_SCOPED",
      filters: { student_id: "student-1", course_id: "course-1" },
    });
  });
});
