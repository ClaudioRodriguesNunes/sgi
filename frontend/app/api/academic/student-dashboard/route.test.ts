import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

function requestWithCookie(cookie: string) {
  return {
    headers: new Headers({ cookie }),
  } as unknown as NextRequest;
}

describe("academic student dashboard proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha resumo do painel com cookie de sessão filtrado", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({
        status: "SEM_PROGRESSO",
        course_id: "curso-ciencia-computacao",
        totals: [],
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(
      requestWithCookie("sgi_session=sessao-1; outro=valor"),
    );

    await expect(response.json()).resolves.toEqual({
      status: "SEM_PROGRESSO",
      course_id: "curso-ciencia-computacao",
      totals: [],
    });
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/student-dashboard",
      {
        headers: {
          cookie: "sgi_session=sessao-1",
        },
        cache: "no-store",
      },
    );
  });
});
