import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

function requestWithCookie(cookie: string) {
  return {
    headers: new Headers({ cookie }),
  } as unknown as NextRequest;
}

describe("academic validator certificate detail proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha detalhe com cookie de sessão filtrado e identificador codificado", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({
        certificate_id: "cert 1",
        activity_title: "Semana Acadêmica",
        docente_status: "SUBMETIDO",
        institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        decision_history: [
          {
            status_type: "docente",
            previous_value: "SUBMETIDO",
            new_value: "VALIDADO_PARCIAL",
            responsible_name: "Validadora Responsável",
            reason: "Primeira decisão parcial.",
            changed_at: "2026-04-01T13:00:00+00:00",
            homologated_hours: 5,
          },
        ],
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(requestWithCookie("sgi_session=sessao-1; outro=valor"), {
      params: Promise.resolve({ certificateId: "cert 1" }),
    });

    await expect(response.json()).resolves.toEqual({
      certificate_id: "cert 1",
      activity_title: "Semana Acadêmica",
      docente_status: "SUBMETIDO",
      institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      decision_history: [
        {
          status_type: "docente",
          previous_value: "SUBMETIDO",
          new_value: "VALIDADO_PARCIAL",
          responsible_name: "Validadora Responsável",
          reason: "Primeira decisão parcial.",
          changed_at: "2026-04-01T13:00:00+00:00",
          homologated_hours: 5,
        },
      ],
    });
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validator-certificates/cert%201",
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
      status: 404,
      json: vi.fn().mockResolvedValue({
        detail: "Certificado submetido não encontrado para análise docente.",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(requestWithCookie("sgi_session=sessao-1"), {
      params: Promise.resolve({ certificateId: "cert-1" }),
    });

    expect(response.status).toBe(404);
    await expect(response.json()).resolves.toEqual({
      detail: "Certificado submetido não encontrado para análise docente.",
    });
  });
});
