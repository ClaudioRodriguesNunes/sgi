import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../_backend";
import { extractSessionCookie } from "../../_sessionCookie";

export async function GET(request: NextRequest) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const search = request.nextUrl?.search ?? "";
  const response = await fetch(buildBackendUrl(`/academic/validator-queue${search}`), {
    headers: {
      cookie: sessionCookie,
    },
    cache: "no-store",
  });

  const payload = await response.json().catch(() => null);
  return NextResponse.json(payload, { status: response.status });
}
