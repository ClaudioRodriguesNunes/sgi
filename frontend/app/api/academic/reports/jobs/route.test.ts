import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

describe("OV2-06 report job BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha sessão, idempotência e corpo sem alterar o contrato", async () => {
    const payload = { task: { task_id: "task-1", status: "PENDING" } };
    const fetchMock = vi.fn().mockResolvedValue({
      status: 202,
      headers: new Headers({ "cache-control": "no-store", "x-correlation-id": "corr-1" }),
      json: vi.fn().mockResolvedValue(payload),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/reports/jobs", {
      method: "POST",
      headers: {
        cookie: "other=x; sgi_session=session-safe",
        "content-type": "application/json",
        "idempotency-key": "idem-12345678",
      },
      body: JSON.stringify({ report_type: "PENDING_VALIDATION", filters: {} }),
    });

    const response = await POST(request);

    expect(response.status).toBe(202);
    await expect(response.json()).resolves.toEqual(payload);
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/reports/jobs",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ report_type: "PENDING_VALIDATION", filters: {} }),
        headers: expect.any(Headers),
      }),
    );
    const headers = fetchMock.mock.calls[0][1].headers as Headers;
    expect(headers.get("cookie")).toBe("sgi_session=session-safe");
    expect(headers.get("idempotency-key")).toBe("idem-12345678");
  });
});
