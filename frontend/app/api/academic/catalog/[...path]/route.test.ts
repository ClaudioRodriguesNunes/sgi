import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST, PUT } from "./route";

function backendResponse(status: number, payload: unknown) {
  return { status, headers: new Headers({ etag: '"7"' }), json: vi.fn().mockResolvedValue(payload) };
}

describe("academic catalog BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([
    [403, "FORBIDDEN"],
    [412, "VERSION_CONFLICT"],
    [409, "UNIQUE_CONFLICT"],
    [409, "DOMAIN_CONFLICT"],
  ])("preserva detail.code em %s %s", async (status, code) => {
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(status, { detail: { code, message: "Conflito contratado." } }));
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/catalog/courses/course-1/grades/grade-1/activities/activity-1/versions", {
      method: "POST",
      headers: { cookie: "outro=valor; sgi_session=sessao", "content-type": "application/json", "if-match": '"3"' },
      body: JSON.stringify({ effective_from: "2026-01-01T00:00:00Z" }),
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades", "grade-1", "activities", "activity-1", "versions"] }) });

    expect(response.status).toBe(status);
    await expect(response.json()).resolves.toEqual({ detail: { code, message: "Conflito contratado." } });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/courses/course-1/grades/grade-1/activities/activity-1/versions",
      expect.objectContaining({ headers: { cookie: "sgi_session=sessao", "if-match": '"3"', "content-type": "application/json" } }),
    );
  });

  it("encaminha atualização DRAFT com If-Match e preserva ETag", async () => {
    const fetchMock = vi.fn().mockResolvedValue(backendResponse(200, { activity_version_id: "version-1", status: "DRAFT" }));
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/catalog/courses/course-1/grades/grade-1/activities/activity-1/versions/version-1", {
      method: "PUT",
      headers: { cookie: "sgi_session=sessao", "if-match": '"4"', "content-type": "application/json" },
      body: JSON.stringify({ effective_from: "2026-01-01T00:00:00Z", items: [], global_rules: [] }),
    });

    const response = await PUT(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades", "grade-1", "activities", "activity-1", "versions", "version-1"] }) });

    expect(response.status).toBe(200);
    expect(response.headers.get("etag")).toBe('"7"');
  });
});
