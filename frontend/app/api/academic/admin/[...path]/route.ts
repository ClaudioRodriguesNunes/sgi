import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../_backend";
import { extractSessionCookie } from "../../../_sessionCookie";

type RouteContext = { params: Promise<{ path: string[] }> };
type Method = "GET" | "POST" | "PUT" | "DELETE";

async function forward(request: NextRequest, context: RouteContext, method: Method) {
  const { path } = await context.params;
  if (!path.length || path.some((segment) => !segment.trim())) {
    return NextResponse.json({ detail: "Caminho administrativo inválido." }, { status: 400 });
  }
  const headers: Record<string, string> = {
    cookie: extractSessionCookie(request.headers.get("cookie")),
  };
  const ifMatch = request.headers.get("if-match");
  if (ifMatch) headers["if-match"] = ifMatch;
  let body: string | undefined;
  if ((method === "POST" || method === "PUT") && request.body !== null) {
    let rawBody: string;
    try {
      rawBody = await request.text();
    } catch {
      return NextResponse.json({ detail: "Payload JSON inválido." }, { status: 400 });
    }
    if (rawBody.length > 0) {
      let payload: unknown;
      try {
        payload = JSON.parse(rawBody);
      } catch {
        return NextResponse.json({ detail: "Payload JSON inválido." }, { status: 400 });
      }
      if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
        return NextResponse.json({ detail: "Payload JSON inválido." }, { status: 400 });
      }
      headers["content-type"] = "application/json";
      body = JSON.stringify(payload);
    }
  }
  try {
    const response = await fetch(
      buildBackendUrl(`/academic/admin/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`),
      { method, headers, body, cache: "no-store" },
    );
    const payload: unknown = await response.json().catch(() => null);
    const responseHeaders = new Headers();
    const etag = response.headers.get("etag");
    if (etag) responseHeaders.set("etag", etag);
    return NextResponse.json(payload, { status: response.status, headers: responseHeaders });
  } catch {
    return NextResponse.json(
      { detail: "Não foi possível alcançar o backend para administrar o catálogo." },
      { status: 502 },
    );
  }
}

export function GET(request: NextRequest, context: RouteContext) {
  return forward(request, context, "GET");
}
export function POST(request: NextRequest, context: RouteContext) {
  return forward(request, context, "POST");
}
export function PUT(request: NextRequest, context: RouteContext) {
  return forward(request, context, "PUT");
}
export function DELETE(request: NextRequest, context: RouteContext) {
  return forward(request, context, "DELETE");
}
