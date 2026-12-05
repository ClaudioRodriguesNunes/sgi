import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { POST } from "./route";

describe("certificate OCR proxy route", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("exige If-Match antes de chamar o backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const request = { headers: new Headers() } as unknown as NextRequest;

    const response = await POST(request, { params: Promise.resolve({ metadataId: "metadata-1", fileId: "file-1" }) });

    expect(response.status).toBe(428);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("encaminha somente ids, precondição e sessão", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ state: "NO_TEXT" }), {
      status: 200,
      headers: { "content-type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const request = {
      headers: new Headers({ cookie: "sgi_session=session-value", "if-match": '"4"' }),
      signal: new AbortController().signal,
    } as unknown as NextRequest;

    const response = await POST(request, { params: Promise.resolve({ metadataId: "metadata 1", fileId: "file/1" }) });

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/certificate-metadata/metadata%201/files/file%2F1/ocr",
      expect.objectContaining({
        method: "POST",
        headers: { cookie: "sgi_session=session-value", "If-Match": '"4"' },
      }),
    );
  });
});
