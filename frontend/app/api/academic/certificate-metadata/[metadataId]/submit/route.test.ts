import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

function requestWithCookie(cookie: string) {
  return {
    headers: new Headers({ cookie }),
  } as unknown as NextRequest;
}

describe("certificate metadata submit proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha confirmação interna com cookie de sessão filtrado", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      json: vi.fn().mockResolvedValue({
        certificate_id: "cert-1",
        metadata_id: "metadata 1",
        docente_status: "SUBMETIDO",
        institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(requestWithCookie("sgi_session=sessao-1; outro=valor"), {
      params: Promise.resolve({ metadataId: "metadata 1" }),
    });

    await expect(response.json()).resolves.toEqual({
      certificate_id: "cert-1",
      metadata_id: "metadata 1",
      docente_status: "SUBMETIDO",
      institutional_status: "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
    });
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/certificate-metadata/metadata%201/submit",
      {
        method: "POST",
        headers: {
          cookie: "sgi_session=sessao-1",
        },
        cache: "no-store",
      },
    );
  });
});
