import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET, POST } from "./route";

describe("student binding BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("preserva status e código estruturado e filtra cookies", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 409,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ detail: { code: "BINDING_FINAL", message: "Vínculo final." } }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/binding", {
      headers: { cookie: "sgi_session=session-1; other=secret" },
    });

    const response = await GET(request);

    expect(response.status).toBe(409);
    await expect(response.json()).resolves.toEqual({ detail: { code: "BINDING_FINAL", message: "Vínculo final." } });
    expect(fetchMock).toHaveBeenCalledWith("http://127.0.0.1:8000/academic/binding", expect.objectContaining({ headers: { cookie: "sgi_session=session-1" }, cache: "no-store" }));
  });

  it("encaminha somente matrícula e preserva o backend como autoridade", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ status: 201, headers: new Headers(), json: vi.fn().mockResolvedValue({ status: "PENDING_CONFIRMATION" }) });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/binding", { method: "POST", body: JSON.stringify({ enrollment: "202600001" }) });

    const response = await POST(request);

    expect(response.status).toBe(201);
    const [, init] = fetchMock.mock.calls[0];
    expect(init.body).toBe(JSON.stringify({ enrollment: "202600001" }));
    expect(init.headers).not.toHaveProperty("authorization");
  });
});
