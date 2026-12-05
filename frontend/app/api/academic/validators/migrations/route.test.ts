import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";
import { POST } from "./[requestId]/decision/route";

function backendResponse(status: number, payload: unknown) {
  const bytes = new TextEncoder().encode(JSON.stringify(payload)).buffer;
  return {
    status,
    headers: new Headers({ "content-type": "application/json", etag: '"3"' }),
    arrayBuffer: vi.fn().mockResolvedValue(bytes),
  };
}

describe("validator migration BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("mantém o contrato de listagem do Curso delegado", async () => {
    const payload = [{ request_id: "mig-1", state: "NEEDS_INFORMATION", state_version: 2 }];
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(200, payload));
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(new NextRequest("http://localhost/api/academic/validators/migrations", {
      headers: { cookie: "sgi_session=session-2" },
    }));

    expect(response.status).toBe(200);
    expect(response.headers.get("etag")).toBe('"3"');
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith("http://127.0.0.1:8000/academic/validators/migrations", expect.anything());
  });

  it("preserva um 409 de decisão sem duplicar autorização", async () => {
    const payload = { detail: { code: "STATE_CONFLICT", message: "Solicitação alterada." } };
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(409, payload));
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      new NextRequest("http://localhost/api/academic/validators/migrations/mig-1/decision", {
        method: "POST",
        headers: { cookie: "sgi_session=session-2", "if-match": '"2"' },
        body: JSON.stringify({ state: "APPROVED", justification: "Sucessão conferida." }),
      }),
      { params: Promise.resolve({ requestId: "mig-1" }) },
    );

    expect(response.status).toBe(409);
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock.mock.calls[0][1].headers).toEqual({ cookie: "sgi_session=session-2", "content-type": "application/json" });
  });
});

