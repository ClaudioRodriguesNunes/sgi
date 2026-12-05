import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AcademicCatalogAdmin } from "./AcademicCatalogAdmin";

function response(status: number, payload: unknown) {
  return { ok: status >= 200 && status < 300, status, json: vi.fn().mockResolvedValue(payload) };
}

const course = { course_id: "course-1", name: "Curso sintético", code: "OV8", active: false, administrative_status: "DRAFT", version: 1 };
const grade = { grade_id: "grade-1", course_id: "course-1", name: "Grade 2026", active: false, admission_year_start: 2026, admission_year_end: null, administrative_status: "DRAFT", version: 1 };
const successionOptions = [{ grade_id: "grade-2", course_id: "course-1", name: "Grade 2027", active: true, admission_year_start: 2027, admission_year_end: null, administrative_status: "ACTIVE", version: 1 }];

function activity(id: string, name: string, state: "DRAFT" | "ACTIVE" | "SUPERSEDED" | "INACTIVE") {
  return { activity_id: id, course_id: "course-1", grade_id: "grade-1", name, description: null, required_hours: 20, state, version: 1, created_by: "admin", created_at: "2026-10-23T10:00:00Z", approved_by: state === "DRAFT" ? null : "validator", approved_at: state === "DRAFT" ? null : "2026-10-23T11:00:00Z" };
}

function catalogFetch(activities = [activity("activity-1", "Monitoria", "DRAFT")]) {
  return vi.fn().mockImplementation((url: string, init?: RequestInit) => {
    if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, [course]));
    if (url.endsWith("/grades")) return Promise.resolve(response(200, [grade]));
    if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, activities));
    if (url.endsWith("/successions") && !init?.method) return Promise.resolve(response(200, []));
    if (url.endsWith("/succession-options") && !init?.method) return Promise.resolve(response(200, successionOptions));
    throw new Error(`URL inesperada: ${url}`);
  });
}

describe("AcademicCatalogAdmin", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("mantém loading/vazio acessíveis e permite criar curso pelo teclado", async () => {
    const user = userEvent.setup();
    let courses: typeof course[] = [];
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/courses" && init?.method === "POST") { courses = [course]; return Promise.resolve(response(201, course)); }
      if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, courses));
      if (url.endsWith("/grades")) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicCatalogAdmin />);
    expect(await screen.findByText("Nenhum curso cadastrado.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Nome do curso"), "Curso sintético");
    await user.type(screen.getByLabelText("Código do curso"), "OV8");
    await user.click(screen.getByRole("button", { name: "Criar curso" }));

    expect(await screen.findByText("Curso criado em DRAFT.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("permite várias ACs na mesma Grade e não oferece ação pedagógica ao Administrador", async () => {
    const user = userEvent.setup();
    const initial = [activity("activity-1", "Monitoria", "DRAFT"), activity("activity-2", "Pesquisa", "DRAFT")];
    const created = activity("activity-3", "Extensão", "DRAFT");
    const fetchMock = catalogFetch(initial);
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url.endsWith("/activities") && init?.method === "POST") return Promise.resolve(response(201, created));
      if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, [course]));
      if (url.endsWith("/grades")) return Promise.resolve(response(200, [grade]));
      if (url.endsWith("/activities")) return Promise.resolve(response(200, initial));
      if (url.endsWith("/successions") && !init?.method) return Promise.resolve(response(200, []));
      if (url.endsWith("/succession-options") && !init?.method) return Promise.resolve(response(200, successionOptions));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicCatalogAdmin />);
    expect(await screen.findByText("Monitoria")).toBeInTheDocument();
    expect(screen.getByText("Pesquisa")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /aprovar|publicar|inativar versão/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/Categoria|Subcategoria/)).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Nome da AC"), "Extensão");
    await user.click(screen.getByRole("button", { name: "Criar AC estrutural" }));
    expect(await screen.findByText(/AC estrutural criada em DRAFT/)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url, init]) => url.endsWith("/activities") && init?.method === "POST" && !String(init.body).includes("nature"))).toBe(true);
  });

  it("representa DRAFT, ACTIVE, SUPERSEDED e INACTIVE sem colapsar estados", async () => {
    vi.stubGlobal("fetch", catalogFetch([
      activity("a1", "Uma", "DRAFT"), activity("a2", "Duas", "ACTIVE"), activity("a3", "Tres", "SUPERSEDED"), activity("a4", "Quatro", "INACTIVE"),
    ]));
    render(<AcademicCatalogAdmin />);
    expect(await screen.findByText(/DRAFT · aguardando aprovação pedagógica/)).toBeInTheDocument();
    expect(screen.getByText("20h · ACTIVE · estrutura v1")).toBeInTheDocument();
    expect(screen.getByText("20h · SUPERSEDED · estrutura v1")).toBeInTheDocument();
    expect(screen.getByText("20h · INACTIVE · estrutura v1")).toBeInTheDocument();
  });

  it("distingue UNIQUE_CONFLICT de VERSION_CONFLICT e focaliza o erro", async () => {
    const user = userEvent.setup();
    const fetchMock = catalogFetch();
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url.endsWith("/activities") && init?.method === "POST") return Promise.resolve(response(409, { detail: { code: "UNIQUE_CONFLICT", message: "Já existe uma AC com esse nome." } }));
      if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, [course]));
      if (url.endsWith("/grades")) return Promise.resolve(response(200, [grade]));
      if (url.endsWith("/activities")) return Promise.resolve(response(200, [activity("activity-1", "Monitoria", "DRAFT")]));
      if (url.endsWith("/successions") && !init?.method) return Promise.resolve(response(200, []));
      if (url.endsWith("/succession-options") && !init?.method) return Promise.resolve(response(200, successionOptions));
      if (url.endsWith("/courses/course-1") && init?.method === "PUT") return Promise.resolve(response(412, { detail: { code: "VERSION_CONFLICT", message: "A versão está obsoleta." } }));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicCatalogAdmin />);
    await user.type(await screen.findByLabelText("Nome da AC"), "Duplicada");
    await user.click(screen.getByRole("button", { name: "Criar AC estrutural" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/conflito de unicidade/i);
    expect(screen.getByRole("alert")).not.toHaveTextContent(/registro alterado/i);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveFocus());
  });

  it("apresenta erro de carregamento sem inventar ações", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(500, { detail: "Catálogo indisponível." })));
    render(<AcademicCatalogAdmin />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Catálogo indisponível.");
    expect(screen.queryByRole("button", { name: /aprovar|publicar/ })).not.toBeInTheDocument();
  });

  it("configura uma sucessão pela superfície estrutural e relê a relação", async () => {
    const user = userEvent.setup();
    const created = { succession_id: "succession-1", course_id: "course-1", source_grade_id: "grade-1", source_grade_name: "Grade 2026", target_grade_id: "grade-2", target_grade_name: "Grade 2027", effective_from: "2026-01-01", effective_to: null, source_reference: "Resolução sintética", active: false, state: "PREPARATION", state_version: 1, created_at: "2026-10-27T10:00:00Z" };
    const fetchMock = catalogFetch();
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, [course]));
      if (url.endsWith("/grades")) return Promise.resolve(response(200, [grade]));
      if (url.endsWith("/activities")) return Promise.resolve(response(200, []));
      if (url.endsWith("/successions") && init?.method === "POST") return Promise.resolve(response(201, created));
      if (url.endsWith("/successions")) return Promise.resolve(response(200, []));
      if (url.endsWith("/succession-options")) return Promise.resolve(response(200, successionOptions));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicCatalogAdmin />);
    await waitFor(() => expect(screen.getByLabelText("Grade selecionada")).toHaveValue("grade-1"));
    await waitFor(() => expect(screen.getByRole("option", { name: /Grade 2027/ })).toBeInTheDocument());
    await user.selectOptions(screen.getByLabelText("Grade destino elegível"), "grade-2");
    await user.type(screen.getByLabelText("Referência institucional"), "Resolução sintética");
    await user.click(screen.getByRole("button", { name: "Configurar sucessão" }));
    expect(await screen.findByText(/Sucessão criada em preparação/)).toBeInTheDocument();
    expect(screen.getByText("Grade 2026 → Grade 2027")).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url, init]) => url.endsWith("/successions") && init?.method === "POST" && String(init.body).includes('"target_grade_id":"grade-2"'))).toBe(true);
  });

  it("reabre configuração em PREPARATION e consulta o histórico da sucessão", async () => {
    const user = userEvent.setup();
    const current = { succession_id: "succession-1", course_id: "course-1", source_grade_id: "grade-1", source_grade_name: "Grade 2026", target_grade_id: "grade-2", target_grade_name: "Grade 2027", effective_from: "2026-01-01", effective_to: null, source_reference: "Referência inicial", active: false, state: "PREPARATION", state_version: 1, created_at: "2026-10-27T10:00:00Z" };
    const updated = { ...current, source_reference: "Referência corrigida", state_version: 2 };
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, [course]));
      if (url.endsWith("/grades")) return Promise.resolve(response(200, [grade]));
      if (url.endsWith("/activities")) return Promise.resolve(response(200, []));
      if (url.endsWith("/successions/succession-1") && init?.method === "PUT") return Promise.resolve(response(200, updated));
       if (url.endsWith("/successions/succession-1/history")) return Promise.resolve(response(200, [
         { event_id: "event-1", event_type: "CREATED", state_version: 1, occurred_at: "2026-10-27T09:00:00Z", actor_user_id: "admin-1" },
         { event_id: "event-2", event_type: "CONFIGURED", state_version: 2, occurred_at: "2026-10-27T10:00:00Z", actor_user_id: "validator-1" },
         { event_id: "event-3", event_type: "SUBMITTED", state_version: 3, occurred_at: "2026-10-27T11:00:00Z", actor_user_id: null },
       ]));
      if (url.endsWith("/successions")) return Promise.resolve(response(200, [current]));
      if (url.endsWith("/succession-options")) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicCatalogAdmin />);

    await screen.findByText("Grade 2026 → Grade 2027");
    await user.click(screen.getByRole("button", { name: "Editar configuração" }));
    await user.clear(screen.getByLabelText("Referência institucional"));
    await user.type(screen.getByLabelText("Referência institucional"), "Referência corrigida");
    await user.click(screen.getByRole("button", { name: "Salvar configuração" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => url.endsWith("/successions/succession-1") && init?.method === "PUT" && String(init.body).includes('"expected_state_version":1'))).toBe(true));

    await user.click(screen.getByRole("button", { name: "Ver histórico" }));
     const history = screen.getByLabelText("Histórico da sucessão succession-1");
     expect(history).toHaveTextContent(/CREATED · v1/);
     expect(history).toHaveTextContent("Autor (ID institucional): admin-1");
     expect(history).toHaveTextContent("Autor (ID institucional): validator-1");
     expect(history).toHaveTextContent("Autoria não disponível");
     expect(history.querySelectorAll("li")).toHaveLength(3);
     expect(history.querySelectorAll("button")).toHaveLength(0);
     expect(screen.getByText(/Configuração da sucessão salva/)).toBeInTheDocument();
   });

   it("remove histórico anterior quando a nova consulta é negada", async () => {
     const user = userEvent.setup();
     const current = { succession_id: "succession-1", course_id: "course-1", source_grade_id: "grade-1", source_grade_name: "Grade 2026", target_grade_id: "grade-2", target_grade_name: "Grade 2027", effective_from: "2026-01-01", effective_to: null, source_reference: "Referência", active: false, state: "PREPARATION", state_version: 1, created_at: "2026-10-27T10:00:00Z" };
     let historyCalls = 0;
     const fetchMock = vi.fn().mockImplementation((url: string) => {
       if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, [course]));
       if (url.endsWith("/grades")) return Promise.resolve(response(200, [grade]));
       if (url.endsWith("/activities")) return Promise.resolve(response(200, []));
       if (url.endsWith("/successions/succession-1/history")) {
         historyCalls += 1;
         return Promise.resolve(historyCalls === 1 ? response(200, [{ event_id: "event-1", event_type: "CREATED", state_version: 1, occurred_at: "2026-10-27T10:00:00Z", actor_user_id: "admin-1" }]) : response(403, { detail: "Acesso negado." }));
       }
       if (url.endsWith("/successions")) return Promise.resolve(response(200, [current]));
       if (url.endsWith("/succession-options")) return Promise.resolve(response(200, []));
       throw new Error(`URL inesperada: ${url}`);
     });
     vi.stubGlobal("fetch", fetchMock);
     render(<AcademicCatalogAdmin />);

     await screen.findByText("Grade 2026 → Grade 2027");
     const historyButton = screen.getByRole("button", { name: "Ver histórico" });
     await user.click(historyButton);
     expect(await screen.findByText("Autor (ID institucional): admin-1")).toBeInTheDocument();
     await user.click(historyButton);
     expect(await screen.findByText("Histórico indisponível: Acesso negado.")).toBeInTheDocument();
     expect(screen.queryByText("Autor (ID institucional): admin-1")).not.toBeInTheDocument();
   });

  it("expõe ativação administrativa somente para Curso DRAFT e relê o estado", async () => {
    const user = userEvent.setup();
    let currentCourse = { ...course };
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/courses") return Promise.resolve(response(200, [currentCourse]));
      if (url.endsWith("/grades")) return Promise.resolve(response(200, []));
      if (url.endsWith("/activate") && init?.method === "POST") {
        currentCourse = { ...currentCourse, active: true, administrative_status: "ACTIVE", version: 2 };
        return Promise.resolve(response(200, currentCourse));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicCatalogAdmin />);
    await screen.findByRole("button", { name: "Ativar curso" });
    expect(screen.queryByRole("button", { name: /aprovar|publicar/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Ativar curso" }));

    expect(await screen.findByText(/curso ativado administrativamente/i)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Ativar curso" })).not.toBeInTheDocument());
    expect(fetchMock.mock.calls.some(([url, init]) => url.endsWith("/activate") && init?.method === "POST" && init?.headers && String((init.headers as Record<string, string>)["if-match"]).includes('"1"'))).toBe(true);
  });
});
