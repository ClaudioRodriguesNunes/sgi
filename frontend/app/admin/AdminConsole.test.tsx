import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AdminConsole } from "./AdminConsole";

function jsonResponse(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
  };
}

const courseOne = {
  course_id: "curso-1",
  name: "Ciência da Computação",
  code: "CCOMP",
  active: true,
  grades: [],
};

const courseTwo = {
  course_id: "curso-2",
  name: "Sistemas de Informação",
  code: "SI",
  active: true,
  grades: [],
};

const validator = {
  user_id: "validator-1",
  name: "Validadora Existente",
  email: "validadora@example.org",
  profile: "VALIDADOR",
  status: "ATIVA",
  active: true,
};

function privilegeState(
  version = 1,
  courseIds: string[] = [],
  capabilities: string[] = [],
  parameterizedCourseIds: string[] = [],
) {
  return {
    user_id: validator.user_id,
    name: validator.name,
    profile: validator.profile,
    status: validator.status,
    active: validator.active,
    capabilities,
    course_ids: courseIds,
    course_delegations: courseIds.map((course_id) => ({
      course_id,
      active: true,
      can_parameterize_rules: parameterizedCourseIds.includes(course_id),
    })),
    version,
  };
}

describe("AdminConsole", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("carrega estado vazio orientativo e nunca oferece o perfil ALUNO", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url.includes("privileged-identities")) {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, [courseOne]));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);

    expect(await screen.findByText(/nenhum validador disponível/i)).toBeInTheDocument();
    expect(screen.getByText(/nenhuma conta privilegiada encontrada/i)).toBeInTheDocument();
    const profileSelect = screen.getByLabelText("Perfil");
    expect(profileSelect).toHaveTextContent("Validador");
    expect(profileSelect).toHaveTextContent("Administrador");
    expect(profileSelect).not.toHaveTextContent("Aluno");
  });

  it("cria validador, atribui cursos e mantém a conta visível", async () => {
    const user = userEvent.setup();
    let state = privilegeState();
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, [courseOne, courseTwo]));
      }
      if (url === "/sgi/api/accounts/admin/local-identity") {
        return Promise.resolve(jsonResponse(201, validator));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        if (init?.method === "PATCH") {
          state = privilegeState(state.version + 1, [courseOne.course_id]);
        }
        return Promise.resolve(jsonResponse(200, state));
      }
      throw new Error(`URL inesperada: ${url} ${init?.method ?? "GET"}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText(/nenhuma conta privilegiada encontrada/i);

    await user.type(screen.getByLabelText("Nome completo"), "Validadora Existente");
    await user.type(screen.getByLabelText("E-mail"), "validadora@example.org");
    await user.type(screen.getByLabelText("Senha inicial"), "SenhaSegura123");
    await user.click(screen.getByLabelText(/CCOMP/i));
    await user.click(screen.getByRole("button", { name: "Criar conta" }));

    expect(
      await screen.findByText(/conta de validador criada e 1 curso/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Validadora Existente")).toBeInTheDocument();
    expect(screen.getByText("validadora@example.org")).toBeInTheDocument();
    expect(screen.getByLabelText("Senha inicial")).toHaveValue("");
    expect(screen.getByLabelText("Validador existente")).toHaveValue("validator-1");

    const provisionCall = fetchMock.mock.calls.find(
      ([url]) => url === "/sgi/api/accounts/admin/local-identity",
    );
    expect(provisionCall).toBeDefined();
    const body = JSON.parse(String(provisionCall?.[1]?.body));
    expect(body).toEqual({
      name: "Validadora Existente",
      email: "validadora@example.org",
      plain_password: "SenhaSegura123",
      profile: "VALIDADOR",
    });
  });

  it("informa sucesso parcial sem perder a conta criada", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, [courseOne]));
      }
      if (url === "/sgi/api/accounts/admin/local-identity") {
        return Promise.resolve(jsonResponse(201, validator));
      }
      if (
        url === "/sgi/api/accounts/admin/users/validator-1/privileges" &&
        init?.method === "PATCH"
      ) {
        return Promise.resolve(jsonResponse(500, { detail: "Falha controlada." }));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        return Promise.resolve(jsonResponse(200, privilegeState()));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText(/nenhuma conta privilegiada encontrada/i);
    await user.type(screen.getByLabelText("Nome completo"), validator.name);
    await user.type(screen.getByLabelText("E-mail"), validator.email);
    await user.type(screen.getByLabelText("Senha inicial"), "SenhaSegura123");
    await user.click(screen.getByLabelText(/CCOMP/i));
    await user.click(screen.getByRole("button", { name: "Criar conta" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /a conta validadora@example.org foi criada e já pode autenticar/i,
    );
    expect(screen.getByText("Validadora Existente")).toBeInTheDocument();
  });

  it("desativa e atribui vínculos com confirmação e releitura persistida", async () => {
    const user = userEvent.setup();
    const confirmMock = vi.spyOn(window, "confirm").mockReturnValue(true);
    let state = privilegeState(1, [courseOne.course_id]);
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, [validator]));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, [courseOne, courseTwo]));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        if (init?.method === "PATCH") {
          const command = JSON.parse(String(init.body));
          const nextIds = new Set(state.course_ids);
          if (command.operation === "GRANT") nextIds.add(command.value);
          else nextIds.delete(command.value);
          state = privilegeState(state.version + 1, [...nextIds]);
        }
        return Promise.resolve(jsonResponse(200, state));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText("Validadora Existente");
    await user.selectOptions(screen.getByLabelText("Validador existente"), "validator-1");
    expect(await screen.findByLabelText(/CCOMP.*vinculado/i)).toBeChecked();
    await user.click(screen.getByLabelText(/CCOMP.*vinculado/i));
    await user.click(screen.getByLabelText(/SI.*disponível/i));
    await user.click(screen.getByRole("button", { name: /salvar cursos/i }));

    expect(confirmMock).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/escopo de cursos atualizado e persistido/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/SI.*vinculado/i)).toBeChecked();
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          url.endsWith("/privileges") &&
          init?.method === "PATCH" &&
          JSON.parse(String(init.body)).operation === "REVOKE" &&
          JSON.parse(String(init.body)).value === "curso-1",
      ),
    ).toBe(true);
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          url.endsWith("/privileges") &&
          init?.method === "PATCH" &&
          JSON.parse(String(init.body)).operation === "GRANT" &&
          JSON.parse(String(init.body)).value === "curso-2",
      ),
    ).toBe(true);
  });

  it("concede capacidade explícita com a versão administrativa corrente", async () => {
    const user = userEvent.setup();
    let state = privilegeState();
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, [validator]));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        if (init?.method === "PATCH") {
          state = privilegeState(2, [], ["VIEW_AUDIT"]);
        }
        return Promise.resolve(jsonResponse(200, state));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText("Validadora Existente");
    await user.selectOptions(screen.getByLabelText("Usuário-alvo"), "validator-1");
    const capability = await screen.findByRole("checkbox", {
      name: /consultar auditoria/i,
    });
    await user.click(capability);
    await user.click(
      screen.getByRole("button", { name: /salvar perfil e capacidades/i }),
    );

    expect(await screen.findByText(/privilégios atualizados/i)).toBeInTheDocument();
    expect(capability).toBeChecked();
    const patchCall = fetchMock.mock.calls.find(
      ([url, init]) => url.endsWith("/privileges") && init?.method === "PATCH",
    );
    expect(patchCall?.[1]?.headers).toMatchObject({ "if-match": '"1"' });
    expect(JSON.parse(String(patchCall?.[1]?.body))).toEqual({
      operation: "GRANT",
      kind: "CAPABILITY",
      value: "VIEW_AUDIT",
    });
  });

  it("persiste e relê o flag de parametrização na delegação do curso", async () => {
    const user = userEvent.setup();
    let state = privilegeState(1, [courseOne.course_id], [], [courseOne.course_id]);
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, [validator]));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, [courseOne]));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        if (init?.method === "PATCH") {
          const command = JSON.parse(String(init.body));
          state = privilegeState(
            state.version + 1,
            [courseOne.course_id],
            [],
            command.can_parameterize_rules ? [courseOne.course_id] : [],
          );
        }
        return Promise.resolve(jsonResponse(200, state));
      }
      throw new Error(`URL inesperada: ${url} ${init?.method ?? "GET"}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText("Validadora Existente");
    await user.selectOptions(screen.getByLabelText("Validador existente"), "validator-1");

    const parameterization = await screen.findByLabelText(
      /CCOMP · parametrizar regras pedagógicas/i,
    );
    expect(parameterization).toBeChecked();
    await user.click(parameterization);
    await user.click(screen.getByRole("button", { name: /salvar cursos/i }));

    expect(await screen.findByText(/escopo de cursos atualizado e persistido/i)).toBeInTheDocument();
    expect(parameterization).not.toBeChecked();
    const patchCall = fetchMock.mock.calls.find(
      ([url, init]) => url.endsWith("/privileges") && init?.method === "PATCH",
    );
    expect(JSON.parse(String(patchCall?.[1]?.body))).toEqual({
      operation: "GRANT",
      kind: "COURSE",
      value: "curso-1",
      can_parameterize_rules: false,
    });
  });

  it("envia true ao habilitar parametrização em delegação existente", async () => {
    const user = userEvent.setup();
    let state = privilegeState(1, [courseOne.course_id]);
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, [validator]));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, [courseOne]));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        if (init?.method === "PATCH") {
          const command = JSON.parse(String(init.body));
          state = privilegeState(
            state.version + 1,
            [courseOne.course_id],
            [],
            command.can_parameterize_rules ? [courseOne.course_id] : [],
          );
        }
        return Promise.resolve(jsonResponse(200, state));
      }
      throw new Error(`URL inesperada: ${url} ${init?.method ?? "GET"}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText("Validadora Existente");
    await user.selectOptions(screen.getByLabelText("Validador existente"), "validator-1");

    const parameterization = await screen.findByLabelText(
      /CCOMP · parametrizar regras pedagógicas/i,
    );
    expect(parameterization).not.toBeChecked();
    await user.click(parameterization);
    await user.click(screen.getByRole("button", { name: /salvar cursos/i }));

    expect(await screen.findByText(/escopo de cursos atualizado e persistido/i)).toBeInTheDocument();
    expect(parameterization).toBeChecked();
    const patchCall = fetchMock.mock.calls.find(
      ([url, init]) => url.endsWith("/privileges") && init?.method === "PATCH",
    );
    expect(JSON.parse(String(patchCall?.[1]?.body))).toEqual({
      operation: "GRANT",
      kind: "COURSE",
      value: "curso-1",
      can_parameterize_rules: true,
    });
  });

  it("preserva o rascunho diante de conflito e permite recarregar", async () => {
    const user = userEvent.setup();
    let readCount = 0;
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, [validator]));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        if (init?.method === "PATCH") {
          return Promise.resolve(
            jsonResponse(412, {
              detail: {
                code: "ADMINISTRATIVE_VERSION_CONFLICT",
                message: "Estado alterado.",
              },
            }),
          );
        }
        readCount += 1;
        return Promise.resolve(jsonResponse(200, privilegeState(readCount)));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText("Validadora Existente");
    await user.selectOptions(screen.getByLabelText("Usuário-alvo"), "validator-1");
    const capability = await screen.findByRole("checkbox", {
      name: /consultar auditoria/i,
    });
    await user.click(capability);
    await user.click(
      screen.getByRole("button", { name: /salvar perfil e capacidades/i }),
    );

    expect(await screen.findByText(/suas seleções foram preservadas/i)).toBeInTheDocument();
    expect(capability).toBeChecked();
    await user.click(screen.getByRole("button", { name: /recarregar estado/i }));
    await waitFor(() => expect(capability).not.toBeChecked());
    expect(screen.getByText(/estado autoritativo recarregado/i)).toBeInTheDocument();
  });

  it("confirma mudança de perfil e não reaplica capacidades revogadas", async () => {
    const user = userEvent.setup();
    const confirmMock = vi.spyOn(window, "confirm").mockReturnValue(true);
    let state = privilegeState(1, [courseOne.course_id], ["VIEW_AUDIT"]);
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, [validator]));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, [courseOne]));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        if (init?.method === "PATCH") {
          state = {
            ...privilegeState(2),
            profile: "ADMINISTRADOR",
          };
        }
        return Promise.resolve(jsonResponse(200, state));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText("Validadora Existente");
    await user.selectOptions(screen.getByLabelText("Usuário-alvo"), "validator-1");
    await screen.findByRole("checkbox", { name: /consultar auditoria/i });
    await user.selectOptions(screen.getByLabelText("Perfil primário"), "ADMINISTRADOR");
    await user.click(
      screen.getByRole("button", { name: /salvar perfil e capacidades/i }),
    );

    expect(confirmMock).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/capacidades e cursos dependentes foram revogados/i)).toBeInTheDocument();
    const patchCalls = fetchMock.mock.calls.filter(
      ([url, init]) => url.endsWith("/privileges") && init?.method === "PATCH",
    );
    expect(patchCalls).toHaveLength(1);
    expect(JSON.parse(String(patchCalls[0][1]?.body))).toEqual({
      operation: "GRANT",
      kind: "PROFILE",
      value: "ADMINISTRADOR",
    });
  });

  it("permite concluir o provisionamento principal usando teclado", async () => {
    const user = userEvent.setup();
    const createdAdmin = {
      ...validator,
      user_id: "admin-2",
      name: "Admin Teclado",
      email: "admin.teclado@example.org",
      profile: "ADMINISTRADOR",
    };
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/accounts/admin/local-identity") {
        return Promise.resolve(jsonResponse(201, createdAdmin));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await screen.findByText(/nenhum validador disponível/i);
    await user.tab();
    expect(screen.getByLabelText("Nome completo")).toHaveFocus();
    await user.keyboard("Admin Teclado");
    await user.tab();
    await user.keyboard("admin.teclado@example.org");
    await user.tab();
    await user.keyboard("SenhaTeclado123");
    await user.tab();
    await user.selectOptions(screen.getByLabelText("Perfil"), "ADMINISTRADOR");
    await user.tab();
    expect(screen.getByRole("button", { name: "Criar conta" })).toHaveFocus();
    await user.keyboard("{Enter}");

    expect(await screen.findByText(/conta de administrador criada/i)).toBeInTheDocument();
  });

  it("desabilita retenção para validador mesmo quando a capability aparece no catálogo", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === "/sgi/api/accounts/admin/privileged-identities") {
        return Promise.resolve(jsonResponse(200, [validator]));
      }
      if (url === "/sgi/api/academic/admin/courses") {
        return Promise.resolve(jsonResponse(200, []));
      }
      if (url === "/sgi/api/accounts/admin/users/validator-1/privileges") {
        return Promise.resolve(jsonResponse(200, privilegeState()));
      }
      throw new Error(`URL inesperada: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AdminConsole />);
    await user.selectOptions(await screen.findByLabelText("Usuário-alvo"), "validator-1");

    expect(await screen.findByRole("checkbox", { name: /gerenciar retenção/i })).toBeDisabled();
  });
});
