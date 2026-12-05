import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ResetPasswordForm } from "./ResetPasswordForm";

function mockFetch(response: { ok: boolean; body: unknown }) {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: response.ok,
    json: vi.fn().mockResolvedValue(response.body),
  });

  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function fillResetForm(password = "NovaSenhaValida123") {
  const user = userEvent.setup();

  await user.type(screen.getByLabelText(/^nova senha própria do SGI$/i), password);
  await user.type(
    screen.getByLabelText(/confirme a nova senha própria do SGI/i),
    password,
  );

  return user;
}

describe("ResetPasswordForm", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("redefine senha usando token oculto sem abrir sessão automaticamente", async () => {
    const fetchMock = mockFetch({
      ok: true,
      body: {
        message: "Senha da conta local do SGI redefinida com sucesso.",
      },
    });

    render(<ResetPasswordForm initialToken="token-secreto" />);
    const user = await fillResetForm();

    expect(screen.queryByText("token-secreto")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /redefinir senha/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(
      /senha redefinida com sucesso/i,
    );
    expect(screen.getByRole("status")).toHaveTextContent(/entre novamente/i);

    const [, requestInit] = fetchMock.mock.calls[0];
    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/auth/password-recovery/reset",
      expect.objectContaining({ method: "POST" }),
    );
    expect(JSON.parse(String(requestInit.body))).toEqual({
      token: "token-secreto",
      plain_password: "NovaSenhaValida123",
    });
  });

  it("bloqueia redefinição sem token de recuperação", async () => {
    render(<ResetPasswordForm initialToken="" />);

    expect(screen.getByRole("alert")).toHaveTextContent(
      /link de redefinição ausente/i,
    );
    expect(screen.getByRole("button", { name: /redefinir senha/i })).toBeDisabled();
  });

  it("exibe erro quando as senhas não conferem", async () => {
    const user = userEvent.setup();

    render(<ResetPasswordForm initialToken="token-secreto" />);

    await user.type(
      screen.getByLabelText(/^nova senha própria do SGI$/i),
      "SenhaValidaA123",
    );
    await user.type(
      screen.getByLabelText(/confirme a nova senha própria do SGI/i),
      "SenhaValidaB123",
    );
    await user.click(screen.getByRole("button", { name: /redefinir senha/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "As senhas informadas não conferem.",
    );
  });

  it("exibe feedback de artefato inválido ou expirado", async () => {
    mockFetch({
      ok: false,
      body: { detail: "Solicitação de recuperação inválida ou expirada." },
    });

    render(<ResetPasswordForm initialToken="token-secreto" />);
    const user = await fillResetForm();

    await user.click(screen.getByRole("button", { name: /redefinir senha/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Solicitação de recuperação inválida ou expirada.",
    );
  });
});
