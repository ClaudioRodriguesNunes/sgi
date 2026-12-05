import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PATCH, POST } from "./route";

function requestWithCookie(cookie: string, body: unknown) {
  return new NextRequest("http://localhost/api/institutional-forwarding", {
    method: "POST",
    headers: {
      cookie,
      "content-type": "application/json",
    },
    body: JSON.stringify(body),
  });
}

describe("academic validator certificate institutional forwarding proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha registro institucional com cookie filtrado, id codificado e corpo mínimo", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({
        certificate_id: "cert 1",
        docente_status: "VALIDADO",
        institutional_status: "ENCAMINHADO_PARA_TRAMITACAO",
        institutional_forwarding: {
          protocol_reference: "PROTO 2026/001",
          forwarded_at: "2026-04-03",
          registered_at: "2026-04-03T14:00:00+00:00",
          responsible_name: "Validadora Responsável",
        },
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      requestWithCookie("sgi_session=sessao-1; outro=valor", {
        protocol_reference: "PROTO 2026/001",
        forwarded_at: "2026-04-03",
        responsible_user_id: "usuario-forjado",
        status: "CONFIRMADO_ACADEMICAMENTE",
      }),
      {
        params: Promise.resolve({ certificateId: "cert 1" }),
      },
    );

    await expect(response.json()).resolves.toEqual({
      certificate_id: "cert 1",
      docente_status: "VALIDADO",
      institutional_status: "ENCAMINHADO_PARA_TRAMITACAO",
      institutional_forwarding: {
        protocol_reference: "PROTO 2026/001",
        forwarded_at: "2026-04-03",
        registered_at: "2026-04-03T14:00:00+00:00",
        responsible_name: "Validadora Responsável",
      },
    });
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validator-certificates/cert%201/institutional-forwarding",
      {
        method: "POST",
        headers: {
          cookie: "sgi_session=sessao-1",
          "content-type": "application/json",
        },
        body: JSON.stringify({
          protocol_reference: "PROTO 2026/001",
          forwarded_at: "2026-04-03",
        }),
        cache: "no-store",
      },
    );
  });

  it("preserva o status de validação retornado pelo backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 400,
      json: vi.fn().mockResolvedValue({
        detail:
          "Apenas certificado com decisão docente aproveitável pode ser encaminhado.",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      requestWithCookie("sgi_session=sessao-1", {
        protocol_reference: "PROTO 2026/001",
      }),
      {
        params: Promise.resolve({ certificateId: "cert-1" }),
      },
    );

    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({
      detail:
        "Apenas certificado com decisão docente aproveitável pode ser encaminhado.",
    });
  });

  it("encaminha atualização manual de status institucional com corpo mínimo", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({
        certificate_id: "cert 1",
        docente_status: "VALIDADO",
        institutional_status: "AGUARDANDO_CONFIRMACAO_IDUFF",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await PATCH(
      requestWithCookie("sgi_session=sessao-1; outro=valor", {
        status: "AGUARDANDO_CONFIRMACAO_IDUFF",
        docente_status: "RECUSADO",
        responsible_user_id: "usuario-forjado",
      }),
      {
        params: Promise.resolve({ certificateId: "cert 1" }),
      },
    );

    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual({
      certificate_id: "cert 1",
      docente_status: "VALIDADO",
      institutional_status: "AGUARDANDO_CONFIRMACAO_IDUFF",
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validator-certificates/cert%201/institutional-forwarding",
      {
        method: "PATCH",
        headers: {
          cookie: "sgi_session=sessao-1",
          "content-type": "application/json",
        },
        body: JSON.stringify({
          status: "AGUARDANDO_CONFIRMACAO_IDUFF",
        }),
        cache: "no-store",
      },
    );
  });

  it("preserva erro do backend ao atualizar status institucional", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 400,
      json: vi.fn().mockResolvedValue({
        detail: "Status institucional já registrado para este certificado.",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await PATCH(
      requestWithCookie("sgi_session=sessao-1", {
        status: "AGUARDANDO_CONFIRMACAO_IDUFF",
      }),
      {
        params: Promise.resolve({ certificateId: "cert-1" }),
      },
    );

    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({
      detail: "Status institucional já registrado para este certificado.",
    });
  });

  it("retorna erro seguro quando o backend de status institucional não responde", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);

    const response = await PATCH(
      requestWithCookie("sgi_session=sessao-1", {
        status: "AGUARDANDO_CONFIRMACAO_IDUFF",
      }),
      {
        params: Promise.resolve({ certificateId: "cert-1" }),
      },
    );

    expect(response.status).toBe(502);
    await expect(response.json()).resolves.toEqual({
      detail:
        "Não foi possível alcançar o backend do SGI para atualizar o status institucional.",
    });
  });

  it("retorna erro seguro quando o backend não pode ser alcançado", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      requestWithCookie("sgi_session=sessao-1", {
        protocol_reference: "PROTO 2026/001",
      }),
      {
        params: Promise.resolve({ certificateId: "cert-1" }),
      },
    );

    expect(response.status).toBe(502);
    await expect(response.json()).resolves.toEqual({
      detail:
        "Não foi possível alcançar o backend do SGI para registrar o encaminhamento institucional.",
    });
  });

  it("rejeita payload que não seja JSON de objeto", async () => {
    const response = await POST(
      new NextRequest("http://localhost/api/institutional-forwarding", {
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
      detail: "Payload JSON inválido para encaminhamento institucional.",
    });
  });

  it("rejeita payload de atualização institucional que não seja objeto", async () => {
    const response = await PATCH(
      new NextRequest("http://localhost/api/institutional-forwarding", {
        method: "PATCH",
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
      detail: "Payload JSON inválido para status institucional.",
    });
  });
});
