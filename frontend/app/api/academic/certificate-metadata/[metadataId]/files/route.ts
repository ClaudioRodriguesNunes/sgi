import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = { params: Promise<{ metadataId: string }> };

export async function GET(request: NextRequest, context: RouteContext) {
  const { metadataId } = await context.params;
  const response = await fetch(
    buildBackendUrl(`/academic/certificate-metadata/${encodeURIComponent(metadataId)}/files`),
    { headers: { cookie: extractSessionCookie(request.headers.get("cookie")) }, cache: "no-store" },
  );
  const payload = await response.json().catch(() => null);
  const result = NextResponse.json(payload, { status: response.status });
  const etag = response.headers.get("etag");
  if (etag) result.headers.set("ETag", etag);
  return result;
}
