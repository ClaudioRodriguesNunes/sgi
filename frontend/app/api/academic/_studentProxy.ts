import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../_backend";
import { extractSessionCookie } from "../_sessionCookie";

type ForwardOptions = {
  method?: "GET" | "POST" | "PUT";
  body?: string | ArrayBuffer;
  contentType?: string;
  filename?: string;
  ifMatch?: string | null;
};

export const MAX_COMPLEMENT_BODY_BYTES = 2_700_000;
export const MAX_BINARY_UPLOAD_BYTES = 2_000_000;

export class RequestBodyTooLargeError extends Error {
  constructor() {
    super("Payload exceeds the configured request limit.");
  }
}

function safeUnavailableResponse() {
  return NextResponse.json(
    {
      detail: {
        code: "BACKEND_UNAVAILABLE",
        message: "Não foi possível alcançar o backend do SGI.",
      },
    },
    { status: 502, headers: { "cache-control": "no-store" } },
  );
}

export async function forwardStudentRequest(
  request: NextRequest,
  backendPath: string,
  options: ForwardOptions = {},
) {
  const headers: Record<string, string> = {
    cookie: extractSessionCookie(request.headers.get("cookie")),
  };
  const contentType = options.contentType ?? (options.body !== undefined ? "application/json" : undefined);
  if (contentType) headers["content-type"] = contentType;
  if (options.filename) headers["x-sgi-filename"] = options.filename;
  if (options.ifMatch) headers["if-match"] = options.ifMatch;

  try {
    const response = await fetch(buildBackendUrl(backendPath), {
      method: options.method ?? "GET",
      headers,
      body: options.body,
      cache: "no-store",
    });
    const payload = await response.json().catch(() => null);
    const responseHeaders = new Headers({ "cache-control": "no-store" });
    const etag = response.headers.get("etag");
    if (etag) responseHeaders.set("etag", etag);
    return NextResponse.json(payload, {
      status: response.status,
      headers: responseHeaders,
    });
  } catch {
    return safeUnavailableResponse();
  }
}

async function readRequestText(request: NextRequest, maxBytes?: number) {
  const declaredLength = Number(request.headers.get("content-length"));
  if (maxBytes !== undefined && Number.isFinite(declaredLength) && declaredLength > maxBytes) {
    throw new RequestBodyTooLargeError();
  }
  if (!maxBytes || !request.body) {
    const raw = await request.text();
    if (maxBytes !== undefined && new TextEncoder().encode(raw).byteLength > maxBytes) {
      throw new RequestBodyTooLargeError();
    }
    return raw;
  }

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      total += next.value.byteLength;
      if (total > maxBytes) {
        await reader.cancel();
        throw new RequestBodyTooLargeError();
      }
      chunks.push(next.value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(bytes);
}

export async function readRequestBytes(request: NextRequest, maxBytes: number) {
  const declaredLength = Number(request.headers.get("content-length"));
  if (Number.isFinite(declaredLength) && declaredLength > maxBytes) {
    throw new RequestBodyTooLargeError();
  }
  if (!request.body) return new ArrayBuffer(0);

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      total += next.value.byteLength;
      if (total > maxBytes) {
        await reader.cancel();
        throw new RequestBodyTooLargeError();
      }
      chunks.push(next.value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes.buffer;
}

export async function readJsonBody(request: NextRequest, maxBytes?: number) {
  try {
    const raw = await readRequestText(request, maxBytes);
    if (!raw.trim()) return null;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return undefined;
    }
    return JSON.stringify(parsed);
  } catch (error) {
    if (error instanceof RequestBodyTooLargeError) throw error;
    return undefined;
  }
}
