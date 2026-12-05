import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

function request(body: unknown) {
  return new NextRequest("http://localhost/api/accounts/admin/local-identity", {
    method: "POST",
    headers: { cookie: "sgi_session=sessao-admin; outro=valor" },
    body: JSON.stringify(body),
  });
}

describe("admin local identity proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha somente os campos mínimos e o cookie de sessão filtrado", async () => {
    const responseBody = {
      user_id: "validator-1",
      name: "Validadora",
      email: "validadora@example.org",
      profile: "VALIDADOR",
      status: "ATIVA",
      active: true,
    };
    const fetchMock = vi.fn().mockResolvedValue({
      status: 201,
      json: vi.fn().mockResolvedValue(responseBody),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      request({
        ...responseBody,
        plain_password: "SenhaSegura123",
        password_hash: "não deve passar",
      }),
    );

    expect(response.status).toBe(201);
    await expect(response.json()).resolves.toEqual(responseBody);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/accounts/admin/local-identity",
      expect.objectContaining({
        method: "POST",
        headers: {
          cookie: "sgi_session=sessao-admin",
          "content-type": "application/json",
        },
      }),
    );
    const body = JSON.parse(String(fetchMock.mock.calls[0][1].body));
    expect(body).toEqual({
      name: "Validadora",
      email: "validadora@example.org",
      plain_password: "SenhaSegura123",
      profile: "VALIDADOR",
    });
    expect(body).not.toHaveProperty("password_hash");
  });

  it("rejeita ALUNO antes de chamar o backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      request({
        name: "Aluno",
        email: "aluno@id.uff.br",
        plain_password: "SenhaAluno123",
        profile: "ALUNO",
      }),
    );

    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
