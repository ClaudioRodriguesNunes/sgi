import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

function backendResponse(status: number, payload: unknown) {
  return { status, headers: new Headers({ etag: '"4"' }), json: vi.fn().mockResolvedValue(payload) };
}

describe("student migrations BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("lista somente pelo contrato autenticado e preserva status, payload e ETag", async () => {
    const payload = [{ request_id: "m-1", state: "APPROVED" }];
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(200, payload));
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/migrations", {
      headers: { cookie: "outro=valor; sgi_session=sessao" },
    });

    const response = await GET(request);

    expect(response.status).toBe(200);
    expect(response.headers.get("etag")).toBe('"4"');
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/migrations",
      expect.objectContaining({ headers: { cookie: "sgi_session=sessao" }, cache: "no-store" }),
    );
  });

  it("preserva código de autorização do backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(403, { detail: { code: "FORBIDDEN", message: "Acesso negado." } }));
    vi.stubGlobal("fetch", fetchMock);
    const response = await GET(new NextRequest("http://localhost/api/academic/migrations"));

    expect(response.status).toBe(403);
    await expect(response.json()).resolves.toEqual({ detail: { code: "FORBIDDEN", message: "Acesso negado." } });
  });
});
