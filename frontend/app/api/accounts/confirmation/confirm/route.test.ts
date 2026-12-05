import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

describe("confirmation consume BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("mantém o token e encaminha somente a cadeia validável pelo backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({ message: "ok" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/sgi/api/accounts/confirmation/confirm", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Forwarded-For": "2001:db8::7, 2001:db8::2",
        "X-Real-IP": "2001:db8::99",
      },
      body: JSON.stringify({ token: "challenge.secret" }),
    });

    const response = await POST(request);

    expect(response.status).toBe(200);
    const [, init] = fetchMock.mock.calls[0];
    expect(init.headers).toEqual({
      "Content-Type": "application/json",
      "X-Forwarded-For": "2001:db8::7, 2001:db8::2",
    });
    expect(init.body).toBe(JSON.stringify({ token: "challenge.secret" }));
  });
});
