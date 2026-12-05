import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PasswordRecoveryRequestForm } from "./PasswordRecoveryRequestForm";
import PasswordRecoveryPage from "./page";

function mockFetch(response: { ok: boolean; body: unknown }) {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: response.ok,
    json: vi.fn().mockResolvedValue(response.body),
  });

  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("PasswordRecoveryRequestForm", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renderiza /recuperar-senha como recuperação da conta local do SGI", () => {
    render(<PasswordRecoveryPage />);

    expect(
      screen.getByRole("heading", {
        name: /recupere o acesso à conta local do SGI/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/e-mail da conta SGI/i)).toBeInTheDocument();
    expect(screen.getByText(/não autentica com IdUFF/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/senha institucional/i)).not.toBeInTheDocument();
  });

  it("solicita recuperação com resposta neutra sem expor token bruto", async () => {
    const fetchMock = mockFetch({
      ok: true,
      body: {
        message:
          "Se existir uma conta local ativa para esse e-mail, enviaremos as instruções de recuperação de senha.",
      },
    });
    const user = userEvent.setup();

    render(<PasswordRecoveryRequestForm />);

    await user.type(screen.getByLabelText(/e-mail da conta SGI/i), "ALUNA@id.uff.br");
    await user.click(screen.getByRole("button", { name: /solicitar recuperação/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(
      /se existir uma conta local ativa/i,
    );
    expect(screen.getByRole("status")).not.toHaveTextContent("token");

    const [, requestInit] = fetchMock.mock.calls[0];
    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/auth/password-recovery/request",
      expect.objectContaining({ method: "POST" }),
    );
    expect(JSON.parse(String(requestInit.body))).toEqual({
      email: "aluna@id.uff.br",
    });
  });

  it("exibe erro local quando o e-mail não é informado", async () => {
    const user = userEvent.setup();

    render(<PasswordRecoveryRequestForm />);

    await user.click(screen.getByRole("button", { name: /solicitar recuperação/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Informe o e-mail da conta SGI.",
    );
  });
});
