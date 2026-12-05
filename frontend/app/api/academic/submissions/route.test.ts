import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";
import { POST } from "./[...path]/route";

function streamRequest(chunks: Uint8Array[], headers: Record<string, string> = {}) {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
  return new NextRequest("http://localhost/api/academic/submissions/sub-1/evidence", {
    method: "POST",
    headers: { "x-sgi-filename": "certificado.pdf", "content-type": "application/pdf", ...headers },
    body,
    duplex: "half",
  });
}

describe("student submissions BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("preserva status da API e não expõe caminho físico de arquivo", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 413,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ detail: { code: "FILE_TOO_LARGE", message: "Comprovante acima do limite." } }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/submissions/sub-1/evidence", {
      method: "POST",
      headers: { cookie: "sgi_session=session-1; other=secret", "x-sgi-filename": "certificado.pdf", "content-type": "application/pdf" },
      body: "%PDF-1.7",
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["sub-1", "evidence"] }) });

    expect(response.status).toBe(413);
    await expect(response.json()).resolves.toEqual({ detail: { code: "FILE_TOO_LARGE", message: "Comprovante acima do limite." } });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://127.0.0.1:8000/academic/submissions/sub-1/evidence");
    expect(init.headers).toEqual(expect.objectContaining({ cookie: "sgi_session=session-1", "x-sgi-filename": "certificado.pdf" }));
    expect(init.headers).not.toHaveProperty("x-storage-path");
  });

  it("consulta o histórico pelo endpoint mediado", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ status: 200, headers: new Headers(), json: vi.fn().mockResolvedValue([]) });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/submissions", { headers: { cookie: "sgi_session=session-1" } });
    const response = await GET(request);
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith("http://127.0.0.1:8000/academic/submissions", expect.objectContaining({ cache: "no-store" }));
  });

  it("preserva bytes de um upload binário exatamente no limite", async () => {
    const bytes = new Uint8Array(2_000_000);
    bytes.set(new TextEncoder().encode("%PDF-1.7"));
    const fetchMock = vi.fn().mockResolvedValue({
      status: 201,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ evidence_id: "evidence-1" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      streamRequest([bytes], { "content-length": String(bytes.byteLength) }),
      { params: Promise.resolve({ path: ["sub-1", "evidence"] }) },
    );

    expect(response.status).toBe(201);
    const forwarded = fetchMock.mock.calls[0][1].body as ArrayBuffer;
    expect(new Uint8Array(forwarded)).toEqual(bytes);
  }, 20_000);

  it("interrompe stream acima do limite mesmo com Content-Length falsificado", async () => {
    const first = new Uint8Array(2_000_000);
    first.set(new TextEncoder().encode("%PDF-1.7"));
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      streamRequest([first, new Uint8Array([0])], { "content-length": "1" }),
      { params: Promise.resolve({ path: ["sub-1", "evidence"] }) },
    );

    expect(response.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejeita Content-Length maior sem iniciar leitura ou encaminhamento", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const request = streamRequest([new Uint8Array([1])], { "content-length": "2000001" });

    const response = await POST(request, { params: Promise.resolve({ path: ["sub-1", "evidence"] }) });

    expect(response.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
