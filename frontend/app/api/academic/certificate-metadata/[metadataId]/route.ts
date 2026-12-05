import { NextRequest, NextResponse } from "next/server";
import { buildBackendUrl } from "../../../_backend";
import { extractSessionCookie } from "../../../_sessionCookie";

type RouteContext = { params: Promise<{ metadataId: string }> };

async function forward(request: NextRequest, context: RouteContext, method: "GET" | "PUT") {
  const { metadataId } = await context.params;
  const headers: Record<string, string> = { cookie: extractSessionCookie(request.headers.get("cookie")) };
  if (method === "PUT") {
    headers["Content-Type"] = "application/json";
    headers["If-Match"] = request.headers.get("if-match") ?? "";
  }
  const response = await fetch(buildBackendUrl(`/academic/certificate-metadata/${encodeURIComponent(metadataId)}`), {
    method, headers, body: method === "PUT" ? JSON.stringify(await request.json().catch(() => null)) : undefined, cache: "no-store",
  });
  const result = NextResponse.json(await response.json().catch(() => null), { status: response.status });
  const etag = response.headers.get("etag");
  if (etag) result.headers.set("ETag", etag);
  return result;
}

export const GET = (request: NextRequest, context: RouteContext) => forward(request, context, "GET");
export const PUT = (request: NextRequest, context: RouteContext) => forward(request, context, "PUT");
