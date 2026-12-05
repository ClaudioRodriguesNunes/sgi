import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

function requestWithCookie(cookie: string, search = "") {
  return new NextRequest(`http://localhost/api/academic/validator-queue${search}`, {
    headers: { cookie },
  });
}

describe("academic validator queue proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha fila do validador com cookie de sessão filtrado e query preservada", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue([
        {
          certificate_id: "cert-1",
          student_name: "Aluna Um",
          activity_title: "Semana Acadêmica",
          docente_status: "SUBMETIDO",
          institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        },
      ]),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(
      requestWithCookie(
        "sgi_session=sessao-1; outro=valor",
        "?limit=25&student=Aluna&reference_semester=2026.1&category_nature=AC&grade=Grade+V0&docente_status=SUBMETIDO&institutional_status=SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      ),
    );

    await expect(response.json()).resolves.toEqual([
      {
        certificate_id: "cert-1",
        student_name: "Aluna Um",
        activity_title: "Semana Acadêmica",
        docente_status: "SUBMETIDO",
        institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      },
    ]);
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validator-queue?limit=25&student=Aluna&reference_semester=2026.1&category_nature=AC&grade=Grade+V0&docente_status=SUBMETIDO&institutional_status=SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      {
        headers: {
          cookie: "sgi_session=sessao-1",
        },
        cache: "no-store",
      },
    );
  });

  it("preserva o status de erro retornado pelo backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 403,
      json: vi.fn().mockResolvedValue({
        detail: "Apenas contas de validador podem acessar a fila.",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(requestWithCookie("sgi_session=sessao-1"));

    expect(response.status).toBe(403);
    await expect(response.json()).resolves.toEqual({
      detail: "Apenas contas de validador podem acessar a fila.",
    });
  });
});
