import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../../_backend";
import { extractSessionCookie } from "../../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{ validatorUserId: string; courseId: string }>;
};

async function forwardScopeMutation(
  request: NextRequest,
  context: RouteContext,
  method: "PUT" | "DELETE",
) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const ifMatch = request.headers.get("if-match");
  const { validatorUserId, courseId } = await context.params;

  try {
    const response = await fetch(
      buildBackendUrl(
        `/academic/validators/${encodeURIComponent(
          validatorUserId,
        )}/courses/${encodeURIComponent(courseId)}`,
      ),
      {
        method,
        headers: {
          cookie: sessionCookie,
          ...(ifMatch ? { "if-match": ifMatch } : {}),
          ...(method === "PUT" ? { "content-type": "application/json" } : {}),
        },
        ...(method === "PUT"
          ? { body: JSON.stringify({ can_parameterize_rules: false }) }
          : {}),
        cache: "no-store",
      },
    );
    const responsePayload = await response.json().catch(() => null);
    return NextResponse.json(responsePayload, { status: response.status });
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para atualizar o vínculo de curso.",
      },
      { status: 502 },
    );
  }
}

export function PUT(request: NextRequest, context: RouteContext) {
  return forwardScopeMutation(request, context, "PUT");
}

export function DELETE(request: NextRequest, context: RouteContext) {
  return forwardScopeMutation(request, context, "DELETE");
}
