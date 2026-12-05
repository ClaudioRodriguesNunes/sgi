import { NextRequest, NextResponse } from "next/server";
import { buildBackendUrl } from "../../../../../_backend";
import { extractSessionCookie } from "../../../../../_sessionCookie";

type RouteContext = { params: Promise<{ certificateId: string; fileId: string }> };

export async function GET(request: NextRequest, context: RouteContext) {
  const { certificateId, fileId } = await context.params;
  const response = await fetch(buildBackendUrl(
    `/academic/validator-certificates/${encodeURIComponent(certificateId)}/files/${encodeURIComponent(fileId)}`,
  ), { headers: { cookie: extractSessionCookie(request.headers.get("cookie")) }, cache: "no-store" });
  if (!response.ok) return NextResponse.json(await response.json().catch(() => null), { status: response.status });
  return new NextResponse(response.body, { status: response.status, headers: response.headers });
}
