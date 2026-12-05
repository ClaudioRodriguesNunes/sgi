import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

function requestWithCookie(cookie: string) {
  return {
    headers: new Headers({ cookie }),
  } as unknown as NextRequest;
}

describe("academic notifications proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha notificações internas com cookie de sessão filtrado", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue([
        {
          notification_id: "notificacao-1",
          event_type: "CERTIFICATE_SUBMITTED",
          title: "Certificado enviado",
          message: "Envio recebido pelo SGI.",
          related_entity_type: "submitted_certificate",
          related_entity_id: "certificado-1",
          created_at: "2026-05-26T12:00:00+00:00",
        },
      ]),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(
      requestWithCookie("sgi_session=sessao-1; outro=valor"),
    );

    await expect(response.json()).resolves.toEqual([
      {
        notification_id: "notificacao-1",
        event_type: "CERTIFICATE_SUBMITTED",
        title: "Certificado enviado",
        message: "Envio recebido pelo SGI.",
        related_entity_type: "submitted_certificate",
        related_entity_id: "certificado-1",
        created_at: "2026-05-26T12:00:00+00:00",
      },
    ]);
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/notifications",
      {
        headers: {
          cookie: "sgi_session=sessao-1",
        },
        cache: "no-store",
      },
    );
  });
});
