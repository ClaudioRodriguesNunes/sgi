import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{
    metadataId: string;
  }>;
};

const MAX_CERTIFICATE_UPLOAD_BYTES = 2_000_000;
const configuredTimeoutMs = Number(process.env.SGI_CERTIFICATE_UPLOAD_TIMEOUT_MS ?? "12000");
const UPLOAD_TIMEOUT_MS = Number.isFinite(configuredTimeoutMs) && configuredTimeoutMs > 0
  ? configuredTimeoutMs
  : 12_000;

async function readLimitedBody(request: NextRequest): Promise<ArrayBuffer> {
  const reader = request.body?.getReader();
  if (!reader) return new ArrayBuffer(0);
  const chunks: Uint8Array[] = [];
  let total = 0;
  let timeoutId: ReturnType<typeof setTimeout>;
  const deadline = new Promise<never>((_, reject) => {
    timeoutId = setTimeout(() => reject(new Error("UPLOAD_TIMEOUT")), UPLOAD_TIMEOUT_MS);
  });
  try {
    while (true) {
      const { done, value } = await Promise.race([reader.read(), deadline]);
      if (done) break;
      total += value.byteLength;
      if (total > MAX_CERTIFICATE_UPLOAD_BYTES) throw new Error("FILE_TOO_LARGE");
      chunks.push(value);
    }
  } finally {
    clearTimeout(timeoutId!);
  }
  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body.buffer;
}

export async function POST(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { metadataId } = await context.params;
  const filename = request.headers.get("x-sgi-filename") ?? "";
  const contentType = request.headers.get("content-type") ?? "application/octet-stream";
  const ifMatch = request.headers.get("if-match");
  const idempotencyKey = request.headers.get("idempotency-key");
  if (!ifMatch || !idempotencyKey) {
    return NextResponse.json(
      { detail: { code: "PRECONDITION_REQUIRED", message: "Informe If-Match e Idempotency-Key para o anexo." } },
      { status: 428 },
    );
  }
  const declaredContentLength = request.headers.get("content-length");
  const contentLength = declaredContentLength === null ? Number.NaN : Number(declaredContentLength);
  if (
    Number.isFinite(contentLength) &&
    contentLength > MAX_CERTIFICATE_UPLOAD_BYTES
  ) {
    return NextResponse.json(
      { detail: { code: "FILE_TOO_LARGE", message: "O arquivo comprobatório excede o tamanho máximo permitido." } },
      { status: 413 },
    );
  }

  let body: ArrayBuffer;
  try {
    body = await readLimitedBody(request);
  } catch (error) {
    const timeout = error instanceof Error && error.message === "UPLOAD_TIMEOUT";
    return NextResponse.json(
      { detail: { code: timeout ? "UPLOAD_TIMEOUT" : "FILE_TOO_LARGE", message: timeout ? "O tempo de leitura do arquivo foi excedido." : "O arquivo comprobatório excede o tamanho máximo permitido." } },
      { status: timeout ? 408 : 413 },
    );
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), UPLOAD_TIMEOUT_MS);

  let response: Response;
  try {
    response = await fetch(
      buildBackendUrl(
        `/academic/certificate-metadata/${encodeURIComponent(metadataId)}/file`,
      ),
      {
        method: "POST",
        headers: {
          "Content-Type": contentType,
          "X-SGI-Filename": filename,
          "If-Match": ifMatch,
          "Idempotency-Key": idempotencyKey,
          "X-SGI-Correlation-ID": request.headers.get("x-sgi-correlation-id") ?? "",
          cookie: sessionCookie,
        },
        body,
        cache: "no-store",
        signal: controller.signal,
      },
    );
  } catch (error) {
    const timeout =
      typeof error === "object" &&
      error !== null &&
      "name" in error &&
      error.name === "AbortError";
    return NextResponse.json(
      { detail: { code: timeout ? "UPLOAD_TIMEOUT" : "BACKEND_UNAVAILABLE", message: timeout ? "O backend excedeu o tempo do upload." : "Não foi possível alcançar o backend do SGI." } },
      { status: timeout ? 504 : 503 },
    );
  } finally {
    clearTimeout(timeoutId);
  }

  const payload = await response.json().catch(() => null);
  const result = NextResponse.json(payload, { status: response.status });
  const etag = response.headers.get("etag");
  if (etag) result.headers.set("ETag", etag);
  return result;
}
