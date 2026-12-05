import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../_backend";
import { extractSessionCookie } from "../../../_sessionCookie";

export async function GET(request: NextRequest) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const profile = request.nextUrl.searchParams.get("profile");
  const query = profile ? `?profile=${encodeURIComponent(profile)}` : "";

  try {
    const response = await fetch(
      buildBackendUrl(`/accounts/admin/privileged-identities${query}`),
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
          "Não foi possível alcançar o backend do SGI para listar as contas privilegiadas.",
      },
      { status: 502 },
    );
  }
}
