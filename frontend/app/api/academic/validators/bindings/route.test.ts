import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";
import { POST } from "./[bindingId]/decision/route";

function backendResponse(status: number, payload: unknown) {
  const bytes = new TextEncoder().encode(JSON.stringify(payload)).buffer;
  return {
    status,
    headers: new Headers({ "content-type": "application/json", etag: '"7"' }),
    arrayBuffer: vi.fn().mockResolvedValue(bytes),
  };
}

describe("validator binding BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("filtra a sessão, preserva status, detail.code e ETag", async () => {
    const payload = { detail: { code: "FORBIDDEN", message: "Escopo não autorizado." } };
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(403, payload));
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(new NextRequest("http://localhost/api/academic/validators/bindings?state=pending", {
      headers: { cookie: "other=secret; sgi_session=session-1" },
    }));

    expect(response.status).toBe(403);
    expect(response.headers.get("etag")).toBe('"7"');
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validators/bindings?state=pending",
      expect.objectContaining({ headers: { cookie: "sgi_session=session-1" }, cache: "no-store" }),
    );
  });

  it("encaminha a decisão somente ao endpoint fixo do vínculo", async () => {
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(200, { status: "CONFIRMED", state_version: 2 }));
    vi.stubGlobal("fetch", fetchMock);
    const response = await POST(
      new NextRequest("http://localhost/api/academic/validators/bindings/b-1/decision", {
        method: "POST",
        headers: { cookie: "sgi_session=session-1", authorization: "Bearer should-not-forward" },
        body: JSON.stringify({ decision: "CONFIRMED", course_id: "course-a", initial_grade_id: "grade-a", current_grade_id: "grade-a" }),
      }),
      { params: Promise.resolve({ bindingId: "b-1" }) },
    );

    expect(response.status).toBe(200);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://127.0.0.1:8000/academic/validators/bindings/b-1/decision");
    expect(init.headers).toEqual({ cookie: "sgi_session=session-1", "content-type": "application/json" });
    expect(init.headers).not.toHaveProperty("authorization");
  });
});

