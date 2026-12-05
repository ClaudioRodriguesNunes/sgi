import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{ validatorUserId: string }>;
};

export async function GET(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { validatorUserId } = await context.params;

  try {
    const response = await fetch(
      buildBackendUrl(
        `/academic/validators/${encodeURIComponent(validatorUserId)}/courses`,
      ),
      {
        headers: { cookie: sessionCookie },
        cache: "no-store",
      },
    );
    const responsePayload = await response.json().catch(() => null);
    return NextResponse.json(responsePayload, { status: response.status });
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para consultar os cursos do validador.",
      },
      { status: 502 },
    );
  }
}
