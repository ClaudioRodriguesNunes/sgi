import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

describe("validator courses proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("consulta cursos do validador com identificador codificado e sessão filtrada", async () => {
    const payload = [{ course_id: "curso-1", active: true }];
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue(payload),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/validators/id/courses", {
      headers: { cookie: "sgi_session=sessao-admin; outro=valor" },
    });

    const response = await GET(request, {
      params: Promise.resolve({ validatorUserId: "validator/1" }),
    });

    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validators/validator%2F1/courses",
      {
        headers: { cookie: "sgi_session=sessao-admin" },
        cache: "no-store",
      },
    );
  });
});
