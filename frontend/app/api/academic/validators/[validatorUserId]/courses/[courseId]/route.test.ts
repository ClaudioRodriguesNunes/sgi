import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DELETE, PUT } from "./route";

const context = {
  params: Promise.resolve({ validatorUserId: "validator-1", courseId: "curso-1" }),
};

describe("validator course mutation proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("atribui curso sem delegar parametrização e preserva status", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({ active: true }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/scope", {
      method: "PUT",
      headers: { cookie: "sgi_session=sessao-admin; outro=valor" },
    });

    const response = await PUT(request, context);

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validators/validator-1/courses/curso-1",
      {
        method: "PUT",
        headers: {
          cookie: "sgi_session=sessao-admin",
          "content-type": "application/json",
        },
        body: JSON.stringify({ can_parameterize_rules: false }),
        cache: "no-store",
      },
    );
  });

  it("desativa vínculo sem corpo e preserva erro do backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 404,
      json: vi.fn().mockResolvedValue({ detail: "Vínculo não encontrado." }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/scope", {
      method: "DELETE",
      headers: { cookie: "sgi_session=sessao-admin" },
    });

    const response = await DELETE(request, context);

    expect(response.status).toBe(404);
    await expect(response.json()).resolves.toEqual({
      detail: "Vínculo não encontrado.",
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validators/validator-1/courses/curso-1",
      {
        method: "DELETE",
        headers: { cookie: "sgi_session=sessao-admin" },
        cache: "no-store",
      },
    );
  });
});
