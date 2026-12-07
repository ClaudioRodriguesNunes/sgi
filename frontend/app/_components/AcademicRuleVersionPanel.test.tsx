import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AcademicRuleVersionPanel, monthToUtcEnd, monthToUtcStart } from "./AcademicRuleVersionPanel";

function response(status: number, payload: unknown) {
  return { ok: status >= 200 && status < 300, status, json: vi.fn().mockResolvedValue(payload) };
}

const contexts = [{ course_id: "course-1", code: "CCOMP", name: "Computação", grades: [{ grade_id: "grade-1", name: "Grade 2026", state_version: 1 }] }];
const draftActivity = { activity_id: "activity-1", name: "Monitoria", required_hours: 40, state: "DRAFT" as const, version: 1 };
const activeActivity = { ...draftActivity, state: "ACTIVE" as const };
const activeVersion = { activity_version_id: "version-active", activity_id: "activity-1", version_number: 1, status: "ACTIVE" as const, checksum: "a".repeat(64), effective_from: "2026-01-01T00:00:00Z", effective_to: null, state_version: 2 };
const catalog = { items: [{ name: "Monitoria", description: null, taxonomy_id: null, rules: [{ rule_kind: "MAX_HOURS", rule_content: { value: 20 } }, { rule_kind: "REQUIRES_PROOF", rule_content: { value: true } }] }], global_rules: [{ rule_kind: "TOTAL_HOURS", rule_content: { value: 40 } }] };
const ruleTypes = [
  { code: "MIN_HOURS", name: "Carga horária mínima", description: "", allows_multiple: true, parameters: [{ key: "value", label: "Horas mínimas", description: "", parameter_type: "number", required: true, minimum: 0 }] },
  { code: "MAX_HOURS", name: "Carga horária máxima", description: "", allows_multiple: true, parameters: [{ key: "value", label: "Horas máximas", description: "", parameter_type: "number", required: true, minimum: 0 }] },
  { code: "REQUIRES_PROOF", name: "Exige comprovante", description: "", allows_multiple: true, parameters: [{ key: "value", label: "Exige comprovante", description: "", parameter_type: "boolean", required: true }] },
  { code: "TOTAL_HOURS", name: "Carga horária total", description: "", allows_multiple: true, parameters: [{ key: "value", label: "Horas totais", description: "", parameter_type: "number", required: true, minimum: 0 }] },
];
const taxonomies = [
  { taxonomy_id: "cat-pesquisa", parent_taxonomy_id: null, name: "Pesquisa", active: true },
  { taxonomy_id: "sub-iniciacao", parent_taxonomy_id: "cat-pesquisa", name: "Iniciação científica", active: true },
  { taxonomy_id: "cat-extensao", parent_taxonomy_id: null, name: "Extensão", active: true },
  { taxonomy_id: "sub-comunidade", parent_taxonomy_id: "cat-extensao", name: "Comunidade", active: true },
];

function panelFetch(options?: { activities?: unknown[]; versions?: unknown[]; catalog?: unknown }) {
  return vi.fn().mockImplementation((url: string, init?: RequestInit) => {
    if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, contexts));
    if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, options?.activities ?? [draftActivity]));
    if (url.endsWith("/rule-types")) return Promise.resolve(response(200, ruleTypes));
    if (url.endsWith("/taxonomies")) return Promise.resolve(response(200, taxonomies));
    if (url.endsWith("/versions") && !init?.method) return Promise.resolve(response(200, options?.versions ?? []));
    if (url.includes("/catalog?")) return Promise.resolve(response(200, options?.catalog ?? catalog));
    throw new Error(`URL inesperada: ${url}`);
  });
}

describe("AcademicRuleVersionPanel", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("invalida a AC e as ações ao trocar para Grade vazia ou com outra AC", async () => {
    const user = userEvent.setup();
    const grades = [{ grade_id: "grade-1", name: "Grade A", state_version: 1 }, { grade_id: "grade-2", name: "Grade B", state_version: 1 }, { grade_id: "grade-3", name: "Grade C", state_version: 1 }];
    const other = { ...activeActivity, activity_id: "activity-2", name: "Extensão" };
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url.endsWith("rule-version-contexts")) return Promise.resolve(response(200, [{ ...contexts[0], grades }]));
      if (url.endsWith("/activities")) return Promise.resolve(response(200, url.includes("grade-1") ? [activeActivity] : url.includes("grade-3") ? [other] : []));
      if (url.endsWith("/rule-types") || url.endsWith("/taxonomies") || url.endsWith("/versions")) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicRuleVersionPanel />);
    expect(await screen.findByLabelText("AC")).toHaveValue("activity-1");
    await user.selectOptions(screen.getByLabelText("Grade"), "grade-2");
    expect(await screen.findByText("Nenhuma AC nesta Grade.")).toBeInTheDocument();
    expect(screen.queryByText("AC não encontrada nesta Grade.")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("AC")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Criar versão DRAFT" })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("grade-2/activities/activity-1"))).toBe(false);
    await user.selectOptions(screen.getByLabelText("Grade"), "grade-3");
    await waitFor(() => expect(screen.getByLabelText("AC")).toHaveValue("activity-2"));
    expect(screen.queryByRole("option", { name: /Monitoria/ })).not.toBeInTheDocument();
  });

  it("nega ações efetivas quando o Professor não possui delegação/capacidade", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(403, { detail: { code: "FORBIDDEN", message: "Professor sem delegação vigente." } }));
      throw new Error(`URL inesperada: ${url}`);
    }));
    render(<AcademicRuleVersionPanel />);
    expect(await screen.findByText(/não recebe ações/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /aprovar|publicar|criar versão/i })).not.toBeInTheDocument();
  });

  it("oferece aprovação da AC somente no Curso delegado e envia a precondição", async () => {
    const user = userEvent.setup();
    const fetchMock = panelFetch({ activities: [draftActivity] });
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, contexts));
      if (url.endsWith("/rule-types")) return Promise.resolve(response(200, ruleTypes));
      if (url.endsWith("/taxonomies")) return Promise.resolve(response(200, taxonomies));
      if (url.endsWith("/activities/activity-1/approve")) return Promise.resolve(response(200, { ...draftActivity, state: "ACTIVE" }));
      if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, [draftActivity]));
      if (url.endsWith("/versions") && !init?.method) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicRuleVersionPanel />);
    await user.click(await screen.findByRole("button", { name: "Aprovar AC estrutural" }));
    expect(await screen.findByText(/AC aprovada pelo Professor delegado/)).toBeInTheDocument();
    const approvalCall = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/activities/activity-1/approve"));
    expect(approvalCall?.[1]).toMatchObject({ method: "POST", headers: { "if-match": '"1"' } });
  });

  it("oferece aprovação estrutural da Grade e deixa conflito de versão para o backend", async () => {
    const user = userEvent.setup();
    const gradeContext = [{ ...contexts[0], grades: [{ grade_id: "grade-1", name: "Grade 2026", active: false, state_version: 7 }] }];
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, gradeContext));
      if (url.endsWith("/rule-types")) return Promise.resolve(response(200, ruleTypes));
      if (url.endsWith("/taxonomies")) return Promise.resolve(response(200, taxonomies));
      if (url.endsWith("/grades/grade-1/approve")) return Promise.resolve(response(200, { grade_id: "grade-1", active: true, state_version: 8 }));
      if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicRuleVersionPanel />);
    await user.click(await screen.findByRole("button", { name: "Aprovar Grade" }));
    expect(await screen.findByText("Grade aprovada pelo Professor delegado.")).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url, init]) => String(url).endsWith("/grades/grade-1/approve") && init?.headers && (init.headers as Record<string, string>)["if-match"] === '"7"')).toBe(true);
  });

  it("permite ao Professor delegado iniciar uma Grade sem AC criando a estrutura", async () => {
    const user = userEvent.setup();
    const created = { activity_id: "activity-created", name: "Monitoria", required_hours: 30, state: "DRAFT" as const, version: 1 };
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, contexts));
      if (url.endsWith("/rule-types") || url.endsWith("/taxonomies") || url.endsWith("/versions")) return Promise.resolve(response(200, []));
      if (url.endsWith("/activities") && init?.method === "POST") return Promise.resolve(response(201, created));
      if (url.endsWith("/activities")) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicRuleVersionPanel />);
    await user.type(await screen.findByLabelText("Nome da AC"), "Monitoria");
    await user.type(screen.getByLabelText("Carga horária da AC"), "30");
    await user.click(screen.getByRole("button", { name: "Criar AC estrutural" }));
    expect(await screen.findByText(/AC estrutural criada em DRAFT/)).toBeInTheDocument();
    const call = fetchMock.mock.calls.find(([url, init]) => String(url).endsWith("/activities") && init?.method === "POST");
    expect(call?.[0]).toBe("/sgi/api/academic/admin/courses/course-1/grades/grade-1/activities");
    expect(JSON.parse(String((call?.[1] as RequestInit).body))).toEqual({ name: "Monitoria", required_hours: 30 });
  });

  it("aprova AC e cria versão DRAFT com múltiplas Regras, Regra Global e taxonomia opcional", async () => {
    const user = userEvent.setup();
    const createdVersion = { activity_version_id: "version-draft", activity_id: "activity-1", version_number: 1, status: "DRAFT" as const, checksum: "b".repeat(64), effective_from: "2026-01-01T00:00:00Z", effective_to: null, state_version: 1 };
    let activities: unknown[] = [activeActivity];
    let versions: unknown[] = [];
    const fetchMock = panelFetch({ activities });
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, contexts));
      if (url.endsWith("/rule-types")) return Promise.resolve(response(200, ruleTypes));
      if (url.endsWith("/taxonomies")) return Promise.resolve(response(200, taxonomies));
      if (url.endsWith("/activities") && init?.method === "POST") return Promise.resolve(response(200, activeActivity));
      if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, activities));
      if (url.endsWith("/versions") && init?.method === "POST") { versions = [createdVersion]; return Promise.resolve(response(201, createdVersion)); }
      if (url.endsWith("/versions") && !init?.method) return Promise.resolve(response(200, versions));
      if (url.includes("/catalog?")) return Promise.resolve(response(200, catalog));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicRuleVersionPanel />);
    expect(await screen.findByText(/AC ACTIVE/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Criar versão DRAFT" }));
    expect(screen.getByLabelText("Categoria (opcional)")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Nome da Atividade 1"), "Monitoria");
    await user.click(screen.getByRole("button", { name: "Adicionar Regra à Atividade" }));
    const ruleKinds = screen.getAllByLabelText(/Tipo da Regra/);
    await user.selectOptions(ruleKinds[0], "MAX_HOURS");
    await user.type(screen.getByLabelText("Horas máximas"), "20");
    await user.click(screen.getByRole("button", { name: "Adicionar Regra Global" }));
    await user.selectOptions(screen.getByLabelText("Tipo da Regra Global 1"), "TOTAL_HOURS");
    await user.type(screen.getByLabelText("Horas totais"), "40");
    await user.click(screen.getByRole("button", { name: "Criar versão DRAFT" }));

    expect(await screen.findByText(/Versão DRAFT salva/)).toBeInTheDocument();
    const post = fetchMock.mock.calls.find(([url, init]) => String(url).endsWith("/versions") && init?.method === "POST");
    const payload = JSON.parse(String(post?.[1]?.body));
    expect(payload.items[0].taxonomy_id).toBeNull();
    expect(payload.items[0].rules).toHaveLength(1);
    expect(payload.global_rules).toHaveLength(1);
  });

  it("não edita ACTIVE e diferencia SUPERSEDED/INACTIVE no histórico", async () => {
    const superseded = { ...activeVersion, activity_version_id: "version-old", version_number: 0, status: "SUPERSEDED" as const };
    const inactive = { ...activeVersion, activity_version_id: "version-inactive", version_number: -1, status: "INACTIVE" as const };
    vi.stubGlobal("fetch", panelFetch({ activities: [activeActivity], versions: [activeVersion, superseded, inactive] }));
    render(<AcademicRuleVersionPanel />);
    expect(await screen.findByText(/Conteúdo imutável/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Criar nova versão DRAFT" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Nome da Atividade 1")).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: /SUPERSEDED/ })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /INACTIVE/ })).toBeInTheDocument();
  });

  it("preserva conflito 412/409 sem trocar por mensagem cosmética", async () => {
    const user = userEvent.setup();
    const fetchMock = panelFetch({ activities: [activeActivity] });
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, contexts));
      if (url.endsWith("/rule-types")) return Promise.resolve(response(200, ruleTypes));
      if (url.endsWith("/taxonomies")) return Promise.resolve(response(200, taxonomies));
      if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, [activeActivity]));
      if (url.endsWith("/versions") && init?.method === "POST") return Promise.resolve(response(409, { detail: { code: "UNIQUE_CONFLICT", message: "Checksum já existente." } }));
      if (url.endsWith("/versions") && !init?.method) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicRuleVersionPanel />);
    await user.click(await screen.findByRole("button", { name: "Criar versão DRAFT" }));
    await user.type(screen.getByLabelText("Nome da Atividade 1"), "Monitoria");
    await user.click(screen.getByRole("button", { name: "Criar versão DRAFT" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/conflito de unicidade/i);
    expect(screen.getByRole("alert")).not.toHaveTextContent(/registro alterado/i);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveFocus());
  });

  it("materializa no POST o último rascunho mesmo após outra alteração imediata", async () => {
    const user = userEvent.setup();
    const createdVersion = { activity_version_id: "version-draft", activity_id: "activity-1", version_number: 1, status: "DRAFT" as const, checksum: "b".repeat(64), effective_from: "2026-01-01T00:00:00Z", effective_to: null, state_version: 1 };
    let versions: unknown[] = [];
    const fetchMock = panelFetch({ activities: [activeActivity] });
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, contexts));
      if (url.endsWith("/rule-types")) return Promise.resolve(response(200, ruleTypes));
      if (url.endsWith("/taxonomies")) return Promise.resolve(response(200, taxonomies));
      if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, [activeActivity]));
      if (url.endsWith("/versions") && init?.method === "POST") { versions = [createdVersion]; return Promise.resolve(response(201, createdVersion)); }
      if (url.endsWith("/versions") && !init?.method) return Promise.resolve(response(200, versions));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicRuleVersionPanel />);
    await user.click(await screen.findByRole("button", { name: "Criar versão DRAFT" }));
    fireEvent.change(screen.getByLabelText("Nome da Atividade 1"), { target: { value: "Item DRAFT E2E P0 concorrente" } });
    await user.click(screen.getByRole("button", { name: "Adicionar Regra à Atividade" }));
    await user.selectOptions(screen.getByLabelText("Tipo da Regra"), "MAX_HOURS");
    await user.type(screen.getByLabelText("Horas máximas"), "20");
    await user.click(screen.getByRole("button", { name: "Remover regra" }));
    await user.click(screen.getByRole("button", { name: "Criar versão DRAFT" }));

    const post = fetchMock.mock.calls.find(([url, init]) => String(url).endsWith("/versions") && init?.method === "POST");
    const payload = JSON.parse(String(post?.[1]?.body));
    expect(payload.items[0].name).toBe("Item DRAFT E2E P0 concorrente");
    expect(payload.items[0].rules).toHaveLength(0);
  });

  it("remove imediatamente a mensagem residual ao selecionar AC válida e separa os estados de seleção", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("fetch", panelFetch({ activities: [activeActivity] }));
    render(<AcademicRuleVersionPanel />);
    const activitySelect = await screen.findByLabelText("AC");
    expect(screen.queryByText("AC não encontrada nesta Grade.")).not.toBeInTheDocument();
    await user.selectOptions(activitySelect, "");
    expect(screen.getByText("Selecione uma AC.")).toBeInTheDocument();
    activitySelect.append(new Option("AC incompatível", "activity-incompatível"));
    fireEvent.change(activitySelect, { target: { value: "activity-incompatível" } });
    expect(screen.getByRole("alert")).toHaveTextContent("A AC selecionada não pertence à Grade selecionada.");
  });

  it("preserva a AC retornada quando metadados pedagógicos são negados e não a converte em lista vazia", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/academic/admin/rule-version-contexts") return Promise.resolve(response(200, contexts));
      if (url.endsWith("/activities") && !init?.method) return Promise.resolve(response(200, [activeActivity]));
      if (url.endsWith("/rule-types") || url.endsWith("/taxonomies")) {
        return Promise.resolve(response(403, { detail: { code: "FORBIDDEN", message: "Perfil, capacidade ou delegação por Curso insuficiente para esta operação." } }));
      }
      if (url.endsWith("/versions") && !init?.method) return Promise.resolve(response(200, []));
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AcademicRuleVersionPanel />);

    expect(await screen.findByText(/AC ACTIVE: configuração pedagógica autorizada/)).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Ação não autorizada para este perfil/Curso: Perfil, capacidade ou delegação por Curso insuficiente para esta operação.",
    );
    expect(screen.queryByText("Nenhuma AC nesta Grade.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Criar versão DRAFT" })).toBeInTheDocument();
  });

  it("usa mês/ano, normaliza o intervalo e rejeita vigência inválida antes do POST", async () => {
    expect(monthToUtcStart("2025-01")).toBe("2025-01-01T00:00:00.000Z");
    expect(monthToUtcEnd("2026-12")).toBe("2026-12-31T23:59:59.999Z");
    expect(() => monthToUtcStart("2025-13")).toThrow();

    const user = userEvent.setup();
    const fetchMock = panelFetch({ activities: [activeActivity] });
    vi.stubGlobal("fetch", fetchMock);
    render(<AcademicRuleVersionPanel />);
    await user.click(await screen.findByRole("button", { name: "Criar versão DRAFT" }));
    const start = screen.getByLabelText("Início da vigência (mês/ano)");
    const end = screen.getByLabelText("Fim da vigência (mês/ano, opcional)");
    expect(start).toHaveAttribute("type", "month");
    expect(end).toHaveAttribute("type", "month");
    await user.clear(start);
    await user.type(start, "2026-12");
    await user.type(end, "2026-11");
    await user.type(screen.getByLabelText("Nome da Atividade 1"), "Atividade");
    await user.click(screen.getByRole("button", { name: "Criar versão DRAFT" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("O fim da vigência deve ser posterior ao início.");
    expect(fetchMock.mock.calls.some(([url, init]) => String(url).endsWith("/versions") && init?.method === "POST")).toBe(false);
  });

  it("deriva Categoria e Subcategoria do catálogo institucional e limpa dependência incompatível", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("fetch", panelFetch({ activities: [activeActivity] }));
    render(<AcademicRuleVersionPanel />);
    await user.click(await screen.findByRole("button", { name: "Criar versão DRAFT" }));
    const category = screen.getByLabelText("Categoria (opcional)");
    const subcategory = screen.getByLabelText("Subcategoria (opcional)");
    await user.selectOptions(category, "cat-pesquisa");
    expect(screen.getByRole("option", { name: "Iniciação científica" })).toBeInTheDocument();
    await user.selectOptions(subcategory, "sub-iniciacao");
    await user.selectOptions(category, "cat-extensao");
    expect(subcategory).toHaveValue("");
    expect(screen.getByRole("option", { name: "Comunidade" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Iniciação científica" })).not.toBeInTheDocument();
  });

  it("permite remover atividades, regras da atividade e regras globais antes da persistência", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("fetch", panelFetch({ activities: [activeActivity] }));
    render(<AcademicRuleVersionPanel />);
    await user.click(await screen.findByRole("button", { name: "Criar versão DRAFT" }));
    await user.click(screen.getByRole("button", { name: "Adicionar Atividade" }));
    expect(screen.getAllByRole("button", { name: "Remover atividade" })).toHaveLength(2);
    await user.click(screen.getAllByRole("button", { name: "Remover atividade" })[1]);
    expect(screen.getAllByRole("button", { name: "Remover atividade" })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Adicionar Regra à Atividade" }));
    expect(screen.getByRole("button", { name: "Remover regra" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remover regra" }));
    expect(screen.queryByRole("button", { name: "Remover regra" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Adicionar Regra Global" }));
    await user.click(screen.getByRole("button", { name: "Remover regra global" }));
    expect(screen.queryByRole("button", { name: "Remover regra global" })).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Nome da Atividade 1"), "Atividade preenchida");
    await user.click(screen.getByRole("button", { name: "Adicionar Atividade" }));
    const confirm = vi.fn().mockReturnValue(false);
    vi.stubGlobal("confirm", confirm);
    await user.click(screen.getAllByRole("button", { name: "Remover atividade" })[0]);
    expect(confirm).toHaveBeenCalled();
    expect(screen.getAllByRole("button", { name: "Remover atividade" })).toHaveLength(2);
    confirm.mockReturnValue(true);
    await user.click(screen.getAllByRole("button", { name: "Remover atividade" })[0]);
    expect(screen.getAllByRole("button", { name: "Remover atividade" })).toHaveLength(1);
  });
});
