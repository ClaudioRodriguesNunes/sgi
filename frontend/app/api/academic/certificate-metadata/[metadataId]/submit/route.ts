import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{
    metadataId: string;
  }>;
};

export async function POST(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { metadataId } = await context.params;

  const ifMatch = request.headers.get("if-match");
  const response = await fetch(
    buildBackendUrl(
      `/academic/certificate-metadata/${encodeURIComponent(metadataId)}/submit`,
    ),
    {
      method: "POST",
      headers: {
        cookie: sessionCookie,
        ...(ifMatch ? { "If-Match": ifMatch } : {}),
      },
      cache: "no-store",
    },
  );

  const payload = await response.json().catch(() => null);
  const result = NextResponse.json(payload, { status: response.status });
  const etag = response.headers?.get?.("etag");
  if (etag) result.headers.set("ETag", etag);
  return result;
}
