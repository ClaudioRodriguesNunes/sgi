import { NextRequest, NextResponse } from "next/server";
import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = { params: Promise<{ metadataId: string }> };
export async function POST(request: NextRequest, context: RouteContext) {
  const { metadataId } = await context.params;
  const response = await fetch(buildBackendUrl(`/academic/certificate-metadata/${encodeURIComponent(metadataId)}/withdraw`), {
    method: "POST", headers: { cookie: extractSessionCookie(request.headers.get("cookie")), "If-Match": request.headers.get("if-match") ?? "" }, cache: "no-store",
  });
  const result = NextResponse.json(await response.json().catch(() => null), { status: response.status });
  const etag = response.headers.get("etag");
  if (etag) result.headers.set("ETag", etag);
  return result;
}
