import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

describe("academic courses proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha somente a sessão necessária e preserva a resposta", async () => {
    const payload = [{ course_id: "curso-1", active: true }];
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue(payload),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/courses", {
      headers: { cookie: "outro=valor; sgi_session=sessao-admin" },
    });

    const response = await GET(request);

    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/courses",
      {
        headers: { cookie: "sgi_session=sessao-admin" },
        cache: "no-store",
      },
    );
  });

  it("retorna erro seguro quando o backend está indisponível", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    const request = new NextRequest("http://localhost/api/academic/courses");

    const response = await GET(request);

    expect(response.status).toBe(502);
    await expect(response.json()).resolves.toEqual({
      detail: "Não foi possível alcançar o backend do SGI para listar os cursos ativos.",
    });
  });
});
