import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

const genericRegistrationErrorMessage =
  "Não foi possível concluir o cadastro com os dados informados. Confira as informações ou use Entrar se já possuir conta.";

function registrationRequest() {
  return new Request("http://localhost/api/accounts/local-identity", {
    method: "POST",
    body: JSON.stringify({
      name: "Ana Silva",
      email: "ana.silva@id.uff.br",
      plain_password: "SenhaSgiSegura123",
    }),
  });
}

describe("accounts local identity proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("mascara duplicidade sensível retornada pelo backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 409,
      json: vi.fn().mockResolvedValue({ detail: "Este e-mail já está cadastrado." }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(registrationRequest());

    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({
      detail: genericRegistrationErrorMessage,
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/accounts/local-identity",
      expect.objectContaining({ method: "POST" }),
    );
    const [, requestInit] = fetchMock.mock.calls[0];
    const body = JSON.parse(String(requestInit.body));
    expect(body).toEqual({
      name: "Ana Silva",
      email: "ana.silva@id.uff.br",
      plain_password: "SenhaSgiSegura123",
      profile: "ALUNO",
    });
  });
});
