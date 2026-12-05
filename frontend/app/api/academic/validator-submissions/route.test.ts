import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";
import { GET as GET_PATH, POST } from "./[...path]/route";

function backendResponse(status: number, payload: unknown, contentType = "application/json") {
  const bytes = contentType === "application/json"
    ? new TextEncoder().encode(JSON.stringify(payload)).buffer
    : new TextEncoder().encode(String(payload)).buffer;
  return {
    status,
    headers: new Headers({ "content-type": contentType, etag: '"9"' }),
    arrayBuffer: vi.fn().mockResolvedValue(bytes),
  };
}

describe("validator V25 submission BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("preserva state_version/detail.code e não expõe cookies", async () => {
    const payload = [{ submission_id: "sub-1", status: "SUBMITTED", state_version: 4 }];
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(200, payload));
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(new NextRequest("http://localhost/api/academic/validator-submissions", {
      headers: { cookie: "sgi_session=session-3; other=secret" },
    }));

    expect(response.status).toBe(200);
    expect(response.headers.get("etag")).toBe('"9"');
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock.mock.calls[0][1].headers).toEqual({ cookie: "sgi_session=session-3" });
  });

  it("media evidência sem expor storage path e encaminha decisão V25", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(backendResponse(200, "synthetic-proof", "application/pdf"))
      .mockResolvedValueOnce(backendResponse(412, { detail: { code: "VERSION_CONFLICT", message: "Versão obsoleta." } }));
    vi.stubGlobal("fetch", fetchMock);

    const evidence = await GET_PATH(
      new NextRequest("http://localhost/api/academic/validator-submissions/sub-1/evidence/ev-1", { headers: { cookie: "sgi_session=session-3" } }),
      { params: Promise.resolve({ path: ["sub-1", "evidence", "ev-1"] }) },
    );
    expect(evidence.status).toBe(200);
    expect(evidence.headers.get("content-type")).toBe("application/pdf");
    expect(evidence.headers.get("x-storage-path")).toBeNull();

    const decision = await POST(
      new NextRequest("http://localhost/api/academic/validator-submissions/sub-1/decision", {
        method: "POST",
        headers: { cookie: "sgi_session=session-3", "if-match": '"4"' },
        body: JSON.stringify({ outcome: "APPROVED", recognized_hours: 10, reason: "Revisão sintética." }),
      }),
      { params: Promise.resolve({ path: ["sub-1", "decision"] }) },
    );
    expect(decision.status).toBe(412);
    await expect(decision.json()).resolves.toEqual({ detail: { code: "VERSION_CONFLICT", message: "Versão obsoleta." } });
  });
});

