import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../_backend";
import { extractSessionCookie } from "../_sessionCookie";

export async function proxyOperationalTask(request: NextRequest, backendPath: string, method = "GET") {
  try {
    const response = await fetch(buildBackendUrl(backendPath), {
      method,
      headers: { cookie: extractSessionCookie(request.headers.get("cookie")) },
      cache: "no-store",
    });
    const body = await response.json().catch(() => null);
    return NextResponse.json(body, { status: response.status, headers: { "cache-control": "no-store" } });
  } catch {
    return NextResponse.json(
      { detail: { code: "BACKEND_UNAVAILABLE", message: "Backend indisponível.", correlation_id: "", field_errors: [] } },
      { status: 502, headers: { "cache-control": "no-store" } },
    );
  }
}
