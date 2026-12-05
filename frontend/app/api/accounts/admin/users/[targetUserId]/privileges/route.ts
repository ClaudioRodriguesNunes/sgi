import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../../_backend";
import { extractSessionCookie } from "../../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{ targetUserId: string }>;
};

async function forward(
  request: NextRequest,
  context: RouteContext,
  method: "GET" | "PATCH",
) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { targetUserId } = await context.params;
  const headers: Record<string, string> = { cookie: sessionCookie };
  let body: string | undefined;

  if (method === "PATCH") {
    const ifMatch = request.headers.get("if-match");
    if (!ifMatch) {
      return NextResponse.json(
        { detail: "Informe a versão administrativa antes de alterar." },
        { status: 428 },
      );
    }
    const payload: unknown = await request.json().catch(() => null);
    if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
      return NextResponse.json(
        { detail: "Payload JSON inválido para alteração de privilégio." },
        { status: 400 },
      );
    }
    headers["content-type"] = "application/json";
    headers["if-match"] = ifMatch;
    body = JSON.stringify(payload);
  }

  try {
    const response = await fetch(
      buildBackendUrl(
        `/accounts/admin/users/${encodeURIComponent(targetUserId)}/privileges`,
      ),
      { method, headers, body, cache: "no-store" },
    );
    const responsePayload = await response.json().catch(() => null);
    const responseHeaders = new Headers();
    const etag = response.headers.get("etag");
    if (etag) {
      responseHeaders.set("etag", etag);
    }
    return NextResponse.json(responsePayload, {
      status: response.status,
      headers: responseHeaders,
    });
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para administrar privilégios.",
      },
      { status: 502 },
    );
  }
}

export function GET(request: NextRequest, context: RouteContext) {
  return forward(request, context, "GET");
}

export function PATCH(request: NextRequest, context: RouteContext) {
  return forward(request, context, "PATCH");
}
