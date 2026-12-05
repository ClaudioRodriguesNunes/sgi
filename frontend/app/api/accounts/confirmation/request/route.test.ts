import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

describe("confirmation request BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha a cadeia X-Forwarded-For e não confia em X-Real-IP", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({ message: "ok" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/sgi/api/accounts/confirmation/request", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Forwarded-For": "203.0.113.10, 10.0.0.2",
        "X-Real-IP": "198.51.100.99",
      },
      body: JSON.stringify({ email: "aluno@id.uff.br" }),
    });

    const response = await POST(request);

    expect(response.status).toBe(200);
    const [, init] = fetchMock.mock.calls[0];
    expect(init.headers).toEqual({
      "Content-Type": "application/json",
      "X-Forwarded-For": "203.0.113.10, 10.0.0.2",
    });
  });
});
