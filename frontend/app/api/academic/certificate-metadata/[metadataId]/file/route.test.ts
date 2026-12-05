import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

function requestWithHeaders(
  headers: Record<string, string>,
  body: ArrayBuffer = new ArrayBuffer(0),
) {
  const bytes = new Uint8Array(body);
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      if (bytes.byteLength) controller.enqueue(bytes);
      controller.close();
    },
  });
  return {
    headers: new Headers(headers),
    body: stream,
  } as unknown as NextRequest;
}

describe("certificate metadata file proxy route", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("rejeita upload acima do limite antes de ler o corpo da requisição", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const request = requestWithHeaders({
      "content-length": String(2_000_001),
      "content-type": "application/pdf",
      "x-sgi-filename": "certificado.pdf",
      "if-match": '"1"',
      "idempotency-key": "upload-key-too-large",
    });

    const response = await POST(request, {
      params: Promise.resolve({ metadataId: "metadata-1" }),
    });

    await expect(response.json()).resolves.toEqual({
      detail: {
        code: "FILE_TOO_LARGE",
        message: "O arquivo comprobatório excede o tamanho máximo permitido.",
      },
    });
    expect(response.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("interrompe stream enganoso ao atingir 2.000.001 bytes", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const body = new Uint8Array(2_000_001).buffer;
    const request = requestWithHeaders(
      {
        "content-length": "10",
        "content-type": "application/pdf",
        "x-sgi-filename": "certificado.pdf",
        "if-match": '"1"',
        "idempotency-key": "upload-key-stream",
      },
      body,
    );

    const response = await POST(request, {
      params: Promise.resolve({ metadataId: "metadata-1" }),
    });

    expect(response.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejeita ausência dos headers obrigatórios sem chamar o backend", async () => {
    const fetchMock = vi.fn();
    const getReader = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const request = {
      headers: new Headers({
        "content-type": "application/pdf",
        "x-sgi-filename": "certificado.pdf",
      }),
      body: { getReader },
    } as unknown as NextRequest;

    const response = await POST(request, {
      params: Promise.resolve({ metadataId: "metadata-1" }),
    });

    expect(response.status).toBe(428);
    await expect(response.json()).resolves.toEqual({
      detail: expect.objectContaining({ code: "PRECONDITION_REQUIRED" }),
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(getReader).not.toHaveBeenCalled();
  });

  it("retorna 408 quando a leitura controlada do corpo expira", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn();
    const read = vi.fn(() => new Promise<never>(() => undefined));
    vi.stubGlobal("fetch", fetchMock);
    const request = {
      headers: new Headers({
        "content-type": "application/pdf",
        "x-sgi-filename": "certificado.pdf",
        "if-match": '"1"',
        "idempotency-key": "upload-key-body-timeout",
      }),
      body: { getReader: () => ({ read }) },
    } as unknown as NextRequest;

    const responsePromise = POST(request, {
      params: Promise.resolve({ metadataId: "metadata-1" }),
    });
    await vi.runAllTimersAsync();
    const response = await responsePromise;

    expect(response.status).toBe(408);
    await expect(response.json()).resolves.toEqual({
      detail: expect.objectContaining({ code: "UPLOAD_TIMEOUT" }),
    });
    expect(read).toHaveBeenCalledOnce();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("retorna 504 após encaminhar a intenção quando a chamada ao backend expira", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn((_url: string, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("aborted", "AbortError"));
        });
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const request = requestWithHeaders({
      cookie: "sgi_session=sessao-timeout",
      "content-type": "application/pdf",
      "x-sgi-filename": "certificado.pdf",
      "if-match": '"1"',
      "idempotency-key": "upload-key-backend-timeout",
      "x-sgi-correlation-id": "corr-timeout",
    });

    const responsePromise = POST(request, {
      params: Promise.resolve({ metadataId: "metadata-1" }),
    });
    await vi.runAllTimersAsync();
    const response = await responsePromise;

    expect(response.status).toBe(504);
    await expect(response.json()).resolves.toEqual({
      detail: expect.objectContaining({ code: "UPLOAD_TIMEOUT" }),
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/certificate-metadata/metadata-1/file",
      expect.objectContaining({
        headers: expect.objectContaining({
          "If-Match": '"1"',
          "Idempotency-Key": "upload-key-backend-timeout",
          "X-SGI-Correlation-ID": "corr-timeout",
          cookie: "sgi_session=sessao-timeout",
        }),
        signal: expect.any(AbortSignal),
      }),
    );
  });

  it("encaminha corpo e cookie de sessão quando o tamanho informado é aceitável", async () => {
    const body = new TextEncoder().encode("%PDF-1.4\nconteudo").buffer;
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ file_id: "file-1" }), {
        status: 201,
        headers: { "content-type": "application/json", etag: '"2"' },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const request = requestWithHeaders(
      {
        cookie: "sgi_session=sessao-1; outro=valor",
        "content-length": String(body.byteLength),
        "content-type": "application/pdf",
        "x-sgi-filename": "certificado.pdf",
        "if-match": '"1"',
        "idempotency-key": "upload-key-1",
        "x-sgi-correlation-id": "corr-1",
      },
      body,
    );

    const response = await POST(request, {
      params: Promise.resolve({ metadataId: "metadata 1" }),
    });

    await expect(response.json()).resolves.toEqual({ file_id: "file-1" });
    expect(response.status).toBe(201);
    expect(response.headers.get("etag")).toBe('"2"');
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/certificate-metadata/metadata%201/file",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          "Content-Type": "application/pdf",
          "X-SGI-Filename": "certificado.pdf",
          "If-Match": '"1"',
          "Idempotency-Key": "upload-key-1",
          "X-SGI-Correlation-ID": "corr-1",
          cookie: "sgi_session=sessao-1",
        }),
        body,
        cache: "no-store",
        signal: expect.any(AbortSignal),
      }),
    );
  });
});
