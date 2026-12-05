import { NextResponse } from "next/server";

import { buildBackendUrl } from "../../_backend";
import { extractSessionCookie } from "../../_sessionCookie";

export async function GET(request: Request) {
  try {
    const response = await fetch(buildBackendUrl("/auth/me"), {
      method: "GET",
      headers: {
        cookie: extractSessionCookie(request.headers.get("cookie")),
      },
      cache: "no-store",
    });

    const responseBody = await response.json().catch(() => null);
    return NextResponse.json(responseBody, { status: response.status });
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para validar a sessão.",
      },
      { status: 502 },
    );
  }
}
