import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

function requestWithCookie(cookie: string) {
  return {
    headers: new Headers({ cookie }),
  } as unknown as NextRequest;
}

describe("academic certificates proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha listagem centralizada com cookie de sessão filtrado", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue([
        {
          certificate_id: "cert-1",
          activity_title: "Semana Acadêmica",
          docente_status: "SUBMETIDO",
          institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        },
      ]),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(
      requestWithCookie("sgi_session=sessao-1; outro=valor"),
    );

    await expect(response.json()).resolves.toEqual([
      {
        certificate_id: "cert-1",
        activity_title: "Semana Acadêmica",
        docente_status: "SUBMETIDO",
        institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      },
    ]);
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/certificates",
      {
        headers: {
          cookie: "sgi_session=sessao-1",
        },
        cache: "no-store",
      },
    );
  });
});
