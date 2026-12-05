import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

function requestWithCookie(cookie: string, body: unknown) {
  return new NextRequest("http://localhost/api/decision", {
    method: "POST",
    headers: {
      cookie,
      "content-type": "application/json",
    },
    body: JSON.stringify(body),
  });
}

describe("academic validator certificate decision proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha decisão docente com cookie filtrado, id codificado e corpo JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({
        certificate_id: "cert 1",
        docente_status: "VALIDADO_PARCIAL",
        homologated_hours: 5,
        institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      requestWithCookie("sgi_session=sessao-1; outro=valor", {
        decision: "VALIDADO_PARCIAL",
        homologated_hours: 5,
        justification: "Certificado aceito parcialmente.",
        final_category_id: "cat-1",
        final_subtype: "subcat-1",
        decision_author_name: "Pessoa Forjada",
        decided_at: "2000-01-01T00:00:00+00:00",
      }),
      {
        params: Promise.resolve({ certificateId: "cert 1" }),
      },
    );

    await expect(response.json()).resolves.toEqual({
      certificate_id: "cert 1",
      docente_status: "VALIDADO_PARCIAL",
      homologated_hours: 5,
      institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
    });
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validator-certificates/cert%201/decision",
      {
        method: "POST",
        headers: {
          cookie: "sgi_session=sessao-1",
          "content-type": "application/json",
        },
        body: JSON.stringify({
          decision: "VALIDADO_PARCIAL",
          homologated_hours: 5,
          justification: "Certificado aceito parcialmente.",
          final_category_id: "cat-1",
          final_subtype: "subcat-1",
        }),
        cache: "no-store",
      },
    );
  });

  it("preserva o status de validação retornado pelo backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 400,
      json: vi.fn().mockResolvedValue({
        detail: "Informe a carga horária homologada para validação parcial.",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      requestWithCookie("sgi_session=sessao-1", {
        decision: "VALIDADO_PARCIAL",
        justification: "Carga parcial informada sem horas.",
      }),
      {
        params: Promise.resolve({ certificateId: "cert-1" }),
      },
    );

    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({
      detail: "Informe a carga horária homologada para validação parcial.",
    });
  });

  it("retorna erro seguro quando o backend não pode ser alcançado", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      requestWithCookie("sgi_session=sessao-1", {
        decision: "VALIDADO",
        justification: "Certificado aceito integralmente.",
      }),
      {
        params: Promise.resolve({ certificateId: "cert-1" }),
      },
    );

    expect(response.status).toBe(502);
    await expect(response.json()).resolves.toEqual({
      detail:
        "Não foi possível alcançar o backend do SGI para registrar a decisão docente.",
    });
  });

  it("rejeita payload que não seja JSON de objeto", async () => {
    const response = await POST(
      new NextRequest("http://localhost/api/decision", {
        method: "POST",
        headers: {
          cookie: "sgi_session=sessao-1",
          "content-type": "application/json",
        },
        body: "texto invalido",
      }),
      {
        params: Promise.resolve({ certificateId: "cert-1" }),
      },
    );

    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({
      detail: "Payload JSON inválido para decisão docente.",
    });
  });
});
