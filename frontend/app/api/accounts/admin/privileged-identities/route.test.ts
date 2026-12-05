import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

describe("privileged identities proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("preserva filtro, status e somente o cookie de sessão", async () => {
    const payload = [{ user_id: "validator-1", profile: "VALIDADOR" }];
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue(payload),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest(
      "http://localhost/api/accounts/admin/privileged-identities?profile=VALIDADOR",
      { headers: { cookie: "outro=valor; sgi_session=sessao-admin" } },
    );

    const response = await GET(request);

    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/accounts/admin/privileged-identities?profile=VALIDADOR",
      {
        headers: { cookie: "sgi_session=sessao-admin" },
        cache: "no-store",
      },
    );
  });

  it("preserva erro seguro do backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 403,
      json: vi.fn().mockResolvedValue({ detail: "Acesso negado." }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest(
      "http://localhost/api/accounts/admin/privileged-identities",
    );

    const response = await GET(request);

    expect(response.status).toBe(403);
    await expect(response.json()).resolves.toEqual({ detail: "Acesso negado." });
  });
});
