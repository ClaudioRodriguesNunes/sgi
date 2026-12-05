import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

function requestWithCookie(cookie: string) {
  return {
    headers: new Headers({ cookie }),
  } as unknown as NextRequest;
}

describe("academic validator certificate file proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha arquivo com cookie filtrado e preserva cabeçalhos seguros", async () => {
    const body = new TextEncoder().encode("%PDF-1.4\nconteudo").buffer;
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({
        "content-type": "application/pdf",
        "content-length": String(body.byteLength),
        "content-disposition": 'attachment; filename="certificado.pdf"',
        "cache-control": "private, no-store",
        "x-content-type-options": "nosniff",
      }),
      arrayBuffer: vi.fn().mockResolvedValue(body),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(requestWithCookie("sgi_session=sessao-1; outro=valor"), {
      params: Promise.resolve({ certificateId: "cert 1" }),
    });

    expect(response.status).toBe(200);
    await expect(response.arrayBuffer()).resolves.toEqual(body);
    expect(response.headers.get("content-type")).toBe("application/pdf");
    expect(response.headers.get("content-length")).toBe(String(body.byteLength));
    expect(response.headers.get("content-disposition")).toContain("certificado.pdf");
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validator-certificates/cert%201/file",
      {
        headers: {
          cookie: "sgi_session=sessao-1",
        },
        cache: "no-store",
      },
    );
  });

  it("preserva erro JSON quando o backend não entrega o arquivo", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 404,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({
        detail: "Arquivo comprobatório não encontrado para este certificado.",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(requestWithCookie("sgi_session=sessao-1"), {
      params: Promise.resolve({ certificateId: "cert-1" }),
    });

    expect(response.status).toBe(404);
    await expect(response.json()).resolves.toEqual({
      detail: "Arquivo comprobatório não encontrado para este certificado.",
    });
  });
});
