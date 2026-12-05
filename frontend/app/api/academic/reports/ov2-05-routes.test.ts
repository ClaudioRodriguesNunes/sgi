import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET as getHoursByCategory } from "./hours-by-category/route";
import { GET as getLowWorkload } from "./low-workload-students/route";
import { GET as getAuthorizedCourses } from "../validators/me/courses/route";

describe("OV2-05 report BFF routes", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([
    [getLowWorkload, "low-workload-students"],
    [getHoursByCategory, "hours-by-category"],
  ])("preserva query, sessão, schema e correlação em %s", async (handler, slug) => {
    const payload = {
      items: [],
      page: { page_size: 1, has_more: false, next_cursor: null },
      query_definition: { report_type: "REPORT", filters: { course_id: "course-1", page_size: 1 }, order: [], reference_at: "2026-10-09T12:00:00Z" },
      metric: { name: "PAGE", unit: "ITEMS", value: 0 },
    };
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue(payload),
      headers: new Headers({ "x-sgi-correlation-id": "corr-ov2-05", "cache-control": "no-store" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest(`http://localhost/api/academic/reports/${slug}?course_id=course-1&page_size=1`, {
      headers: { cookie: "other=value; sgi_session=session-validator" },
    });

    const response = await handler(request);

    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(response.headers.get("x-sgi-correlation-id")).toBe("corr-ov2-05");
    await expect(response.json()).resolves.toEqual(payload);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(`http://127.0.0.1:8000/academic/reports/${slug}?course_id=course-1&page_size=1`);
    expect(new Headers(init.headers).get("cookie")).toBe("sgi_session=session-validator");
    expect(init.cache).toBe("no-store");
  });

  it("redige indisponibilidade e mantém no-store", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("postgresql://secret")));
    const request = new NextRequest("http://localhost/api/academic/reports/low-workload-students?course_id=course-1");

    const response = await getLowWorkload(request);

    expect(response.status).toBe(502);
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(await response.text()).not.toContain("postgresql://");
  });

  it("obtém cursos pelo escopo específico de relatórios operacionais", async () => {
    const payload = [{ course_id: "course-1", code: "C1", name: "Curso 1", active: true }];
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue(payload),
      headers: new Headers({ "cache-control": "no-store" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/validators/me/courses", {
      headers: { cookie: "sgi_session=session-validator" },
    });

    const response = await getAuthorizedCourses(request);

    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual(payload);
    const [url] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("http://127.0.0.1:8000/academic/reports/authorized-courses");
  });
});
