import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../_backend";
import { extractSessionCookie } from "../_sessionCookie";

export async function proxyAcademicReport(
  request: NextRequest,
  backendPath: string,
  init: RequestInit = {},
) {
  const headers = new Headers(init.headers);
  headers.set("cookie", extractSessionCookie(request.headers.get("cookie")));
  if (request.headers.get("if-match")) headers.set("if-match", request.headers.get("if-match")!);
  if (request.headers.get("idempotency-key")) headers.set("idempotency-key", request.headers.get("idempotency-key")!);
  try {
    const response = await fetch(buildBackendUrl(`${backendPath}${request.nextUrl.search}`), {
      ...init,
      headers,
      cache: "no-store",
    });
    const payload = await response.json().catch(() => null);
    const output = NextResponse.json(payload, { status: response.status });
    output.headers.set("cache-control", "no-store");
    for (const name of ["cache-control", "etag", "x-correlation-id", "x-sgi-correlation-id", "idempotent-replay"]) {
      const value = response.headers.get(name);
      if (value) output.headers.set(name, value);
    }
    return output;
  } catch {
    return NextResponse.json(
      { detail: { code: "BACKEND_UNAVAILABLE", message: "Backend indisponível.", correlation_id: "", field_errors: [] } },
      { status: 502, headers: { "cache-control": "no-store" } },
    );
  }
}
