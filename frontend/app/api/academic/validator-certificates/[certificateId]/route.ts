import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../_backend";
import { extractSessionCookie } from "../../../_sessionCookie";

type RouteContext = {
  params: Promise<{
    certificateId: string;
  }>;
};

export async function GET(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { certificateId } = await context.params;

  const response = await fetch(
    buildBackendUrl(
      `/academic/validator-certificates/${encodeURIComponent(certificateId)}`,
    ),
    {
      headers: {
        cookie: sessionCookie,
      },
      cache: "no-store",
    },
  );

  const payload = await response.json().catch(() => null);
  const output = NextResponse.json(payload, { status: response.status });
  for (const name of ["etag", "cache-control", "x-correlation-id", "x-sgi-correlation-id"]) {
    const value = response.headers?.get?.(name);
    if (value) output.headers.set(name, value);
  }
  return output;
}
