import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../../_backend";
import { extractSessionCookie } from "../../../../../_sessionCookie";

type RouteContext = { params: Promise<{ taskId: string }> };

export async function GET(request: NextRequest, context: RouteContext) {
  const { taskId } = await context.params;
  try {
    const response = await fetch(buildBackendUrl(`/academic/reports/exports/${encodeURIComponent(taskId)}/download`), {
      headers: { cookie: extractSessionCookie(request.headers.get("cookie")) },
      cache: "no-store",
    });
    const headers = new Headers();
    for (const name of ["content-type", "content-disposition", "x-content-type-options", "cache-control", "x-correlation-id", "x-sgi-correlation-id"]) {
      const value = response.headers.get(name);
      if (value) headers.set(name, value);
    }
    headers.set("cache-control", response.headers.get("cache-control") ?? "private, no-store");
    return new NextResponse(response.body, { status: response.status, headers });
  } catch {
    return NextResponse.json(
      { detail: { code: "BACKEND_UNAVAILABLE", message: "Backend indisponível.", correlation_id: "", field_errors: [] } },
      { status: 502, headers: { "cache-control": "no-store" } },
    );
  }
}
