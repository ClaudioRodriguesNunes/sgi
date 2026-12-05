import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import FirstAccessPage from "./page";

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

describe("FirstAccessPage", () => {
  afterEach(() => {
    cleanup();
    pushMock.mockReset();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("mostra Entrar por padrão antes de solicitar e-mail de cadastro", () => {
    render(<FirstAccessPage />);

    expect(screen.getByRole("tab", { name: /entrar/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("tab", { name: /cadastrar/i })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    expect(screen.getByLabelText(/e-mail da conta SGI/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/senha própria do SGI/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/e-mail institucional/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: /perfil/i })).not.toBeInTheDocument();
  });

  it("troca para cadastro público de aluno sem seletor de perfil", async () => {
    const user = userEvent.setup();
    render(<FirstAccessPage />);

    await user.click(screen.getByRole("tab", { name: /cadastrar/i }));

    expect(screen.getByRole("tab", { name: /cadastrar/i })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByLabelText(/nome completo/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/e-mail institucional/i)).toBeInTheDocument();
    expect(
      screen.getByLabelText(/confirmação da senha própria do SGI/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: /perfil/i })).not.toBeInTheDocument();
  });

  it("permite login local com e-mail não institucional para conta privilegiada já existente", async () => {
    const fetchMock = mockFetch({
      ok: true,
      body: {
        user_id: "admin-1",
        email: "admin.operacional@example.org",
        redirect_to: "/admin",
      },
    });
    const user = userEvent.setup();

    render(<FirstAccessPage />);

    await user.type(
      screen.getByLabelText(/e-mail da conta SGI/i),
      "ADMIN.OPERACIONAL@EXAMPLE.ORG",
    );
    await user.type(screen.getByLabelText(/senha própria do SGI/i), "SenhaAdmin123");
    await user.click(screen.getByRole("button", { name: /entrar no SGI/i }));

    await waitFor(() => expect(pushMock).toHaveBeenCalledWith("/admin"));

    const [, requestInit] = fetchMock.mock.calls[0];
    const body = JSON.parse(String(requestInit.body));
    expect(body).toEqual({
      email: "admin.operacional@example.org",
      plain_password: "SenhaAdmin123",
    });
  });
});
