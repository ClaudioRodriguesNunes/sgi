import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LoginForm } from "./LoginForm";
import LoginPage from "./page";

const pushMock = vi.hoisted(() => vi.fn());

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: pushMock,
  }),
}));

function mockFetch(response: { ok: boolean; body: unknown }) {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: response.ok,
    json: vi.fn().mockResolvedValue(response.body),
  });

  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function fillLoginForm(email = "aluna@id.uff.br") {
  const user = userEvent.setup();

  await user.type(screen.getByLabelText(/e-mail da conta SGI/i), email);
  await user.type(screen.getByLabelText(/senha própria do SGI/i), "SenhaLogin123");

  return user;
}

describe("LoginForm", () => {
  afterEach(() => {
    cleanup();
    pushMock.mockReset();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renderiza a página /login com contexto de conta própria do SGI", () => {
    render(<LoginPage />);

    expect(
      screen.getByRole("heading", {
        name: /acesse o SGI com sua conta própria do sistema/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/e-mail da conta SGI/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/senha própria do SGI/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/senha institucional/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: /perfil/i })).not.toBeInTheDocument();
    expect(screen.getByText(/não autentica via IdUFF/i)).toBeInTheDocument();
  });

  it("submete credenciais locais e redireciona para o destino do perfil", async () => {
    const fetchMock = mockFetch({
      ok: true,
      body: {
        user_id: "user-1",
        email: "aluna@id.uff.br",
        profile: "ALUNO",
        redirect_to: "/aluno",
      },
    });

    render(<LoginForm />);
    const user = await fillLoginForm("ALUNA@id.uff.br");

    await user.click(screen.getByRole("button", { name: /entrar no SGI/i }));

    await waitFor(() => expect(pushMock).toHaveBeenCalledWith("/aluno"));

    const [, requestInit] = fetchMock.mock.calls[0];
    const body = JSON.parse(String(requestInit.body));

    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/auth/login",
      expect.objectContaining({ method: "POST" }),
    );
    expect(body).toEqual({
      email: "aluna@id.uff.br",
      plain_password: "SenhaLogin123",
    });
    expect(body).not.toHaveProperty("profile");
    expect(screen.getByRole("status")).toHaveTextContent(
      "Login realizado com sucesso.",
    );
  });

  it("exibe feedback de erro para credenciais inválidas", async () => {
    mockFetch({
      ok: false,
      body: { detail: "E-mail ou senha inválidos." },
    });

    render(<LoginForm />);
    const user = await fillLoginForm();

    await user.click(screen.getByRole("button", { name: /entrar no SGI/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "E-mail ou senha inválidos.",
    );
    expect(pushMock).not.toHaveBeenCalled();
  });

  it("respeita destinos mockados para perfis privilegiados sem seletor público nem domínio institucional", async () => {
    const privilegedCases = [
      { email: "validador.operacional@example.org", redirectTo: "/validador" },
      { email: "admin.operacional@example.org", redirectTo: "/admin" },
    ];

    for (const { email, redirectTo } of privilegedCases) {
      cleanup();
      pushMock.mockReset();
      const fetchMock = mockFetch({
        ok: true,
        body: {
          user_id: `user-${redirectTo}`,
          email,
          redirect_to: redirectTo,
        },
      });

      render(<LoginForm />);
      const user = await fillLoginForm(email.toUpperCase());

      expect(screen.queryByRole("combobox", { name: /perfil/i })).not.toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: /entrar no SGI/i }));

      await waitFor(() => expect(pushMock).toHaveBeenCalledWith(redirectTo));

      const [, requestInit] = fetchMock.mock.calls[0];
      const body = JSON.parse(String(requestInit.body));
      expect(body).toEqual({
        email,
        plain_password: "SenhaLogin123",
      });
    }
  });
});
