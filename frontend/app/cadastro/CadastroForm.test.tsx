import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CadastroForm } from "./CadastroForm";
import CadastroPage from "./page";

const genericRegistrationErrorMessage =
  "Não foi possível concluir o cadastro com os dados informados. Confira as informações ou use Entrar se já possuir conta.";

function mockFetch(response: { ok: boolean; body: unknown }) {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: response.ok,
    json: vi.fn().mockResolvedValue(response.body),
  });

  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function fillValidForm() {
  const user = userEvent.setup();

  await user.type(screen.getByLabelText(/nome completo/i), "Ana Silva");
  await user.type(
    screen.getByLabelText(/^senha própria do SGI$/i),
    "SenhaSgiSegura123",
  );
  await user.type(
    screen.getByLabelText(/confirmação da senha própria do SGI/i),
    "SenhaSgiSegura123",
  );

  return user;
}

describe("CadastroForm", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renderiza os campos obrigatórios da rodada sem seletor de perfil", () => {
    render(<CadastroForm initialEmail="aluna@id.uff.br" />);

    expect(screen.getByLabelText(/nome completo/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/e-mail institucional/i)).toHaveValue(
      "aluna@id.uff.br",
    );
    expect(screen.getByLabelText(/^senha própria do SGI$/i)).toBeInTheDocument();
    expect(
      screen.getByLabelText(/confirmação da senha própria do SGI/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: /perfil/i })).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/matrícula/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/^curso$/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/grade curricular/i)).not.toBeInTheDocument();
  });

  it("renderiza a página /cadastro com e-mail reaproveitado da query", async () => {
    const page = await CadastroPage({
      searchParams: Promise.resolve({ email: "query@id.uff.br" }),
    });

    render(page);

    expect(
      screen.getByRole("heading", { name: /crie sua conta própria do SGI/i }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/e-mail institucional/i)).toHaveValue(
      "query@id.uff.br",
    );
  });

  it("usa o e-mail inicial como pré-preenchimento editável", async () => {
    const user = userEvent.setup();
    render(<CadastroForm initialEmail="entrada@id.uff.br" />);

    const emailInput = screen.getByLabelText(/e-mail institucional/i);

    expect(emailInput).toHaveValue("entrada@id.uff.br");

    await user.clear(emailInput);
    await user.type(emailInput, "manual@id.uff.br");

    expect(emailInput).toHaveValue("manual@id.uff.br");
  });

  it("submete dados válidos para a fronteira local sem enviar perfil", async () => {
    const fetchMock = mockFetch({
      ok: true,
      body: { user_id: "user-1", email: "aluna@id.uff.br" },
    });

    render(<CadastroForm initialEmail="ALUNA@id.uff.br" />);
    const user = await fillValidForm();

    await user.click(screen.getByRole("button", { name: /criar conta própria do SGI/i }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

    const [, requestInit] = fetchMock.mock.calls[0];
    const body = JSON.parse(String(requestInit.body));

    expect(fetchMock).toHaveBeenCalledWith(
      "/sgi/api/accounts/local-identity",
      expect.objectContaining({ method: "POST" }),
    );
    expect(body).toEqual({
      name: "Ana Silva",
      email: "aluna@id.uff.br",
      plain_password: "SenhaSgiSegura123",
    });
    expect(body).not.toHaveProperty("profile");
    expect(screen.getByRole("status")).toHaveTextContent(
      "Enviamos um link de confirmação",
    );
    expect(screen.getByRole("status")).not.toHaveTextContent("US-03");
  });

  it("exibe feedback neutro para duplicidade sem confirmar conta existente", async () => {
    mockFetch({
      ok: false,
      body: { detail: genericRegistrationErrorMessage },
    });

    render(<CadastroForm initialEmail="duplicado@id.uff.br" />);
    const user = await fillValidForm();

    await user.click(screen.getByRole("button", { name: /criar conta própria do SGI/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(genericRegistrationErrorMessage);
    expect(alert).not.toHaveTextContent(/já está cadastrado/i);
    expect(alert).not.toHaveTextContent(/conta existente/i);
    expect(alert).not.toHaveTextContent(/usuário existente/i);
    expect(alert).not.toHaveTextContent(/e-mail em uso/i);
  });

  it("mascara eventual detalhe sensível de duplicidade recebido pelo cliente", async () => {
    mockFetch({
      ok: false,
      body: { detail: "Este e-mail já está cadastrado." },
    });

    render(<CadastroForm initialEmail="duplicado@id.uff.br" />);
    const user = await fillValidForm();

    await user.click(screen.getByRole("button", { name: /criar conta própria do SGI/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(genericRegistrationErrorMessage);
    expect(alert).not.toHaveTextContent("Este e-mail já está cadastrado.");
  });

  it("exibe feedback local para e-mail fora do domínio institucional", async () => {
    const fetchMock = mockFetch({
      ok: true,
      body: { user_id: "user-1" },
    });

    render(<CadastroForm initialEmail="aluna@example.com" />);
    const user = await fillValidForm();

    await user.click(screen.getByRole("button", { name: /criar conta própria do SGI/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Informe um e-mail institucional do domínio id.uff.br.",
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
