import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET as adminDashboard } from "./admin-dashboard/route";
import { GET as validatorDashboard } from "./validator-dashboard/route";

describe("dashboard BFF routes OV2-07", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([
    ["validator", validatorDashboard, "/academic/validator-dashboard"],
    ["admin", adminDashboard, "/academic/admin-dashboard"],
  ])("encaminha dashboard %s com filtros, sessão e idempotência", async (_, handler, path) => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 202,
      headers: new Headers({ "x-correlation-id": "corr-1" }),
      json: vi.fn().mockResolvedValue({ task_id: "task-1", state: "QUEUED" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest(
      `http://localhost/api${path}?course_id=course-1&reference_semester=2026.1`,
      {
        headers: {
          cookie: "sgi_session=session-1; ignored=value",
          "idempotency-key": "idem-dashboard-1234",
        },
      },
    );

    const response = await handler(request);

    expect(response.status).toBe(202);
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(response.headers.get("x-correlation-id")).toBe("corr-1");
    await expect(response.json()).resolves.toEqual({
      task_id: "task-1",
      state: "QUEUED",
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(
      `http://127.0.0.1:8000${path}?course_id=course-1&reference_semester=2026.1`,
    );
    const headers = new Headers((init as RequestInit).headers);
    expect(headers.get("cookie")).toBe("sgi_session=session-1");
    expect(headers.get("idempotency-key")).toBe("idem-dashboard-1234");
  });
});
