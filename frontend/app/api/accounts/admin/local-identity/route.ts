import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../_backend";
import { extractSessionCookie } from "../../../_sessionCookie";

type PrivilegedIdentityPayload = {
  name?: unknown;
  email?: unknown;
  plain_password?: unknown;
  profile?: unknown;
};

export async function POST(request: NextRequest) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const payload: unknown = await request.json().catch(() => null);
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return NextResponse.json(
      { detail: "Payload JSON inválido para provisionamento." },
      { status: 400 },
    );
  }

  const privilegedPayload = payload as PrivilegedIdentityPayload;
  if (
    privilegedPayload.profile !== "VALIDADOR" &&
    privilegedPayload.profile !== "ADMINISTRADOR"
  ) {
    return NextResponse.json(
      { detail: "Selecione o perfil VALIDADOR ou ADMINISTRADOR." },
      { status: 400 },
    );
  }

  try {
    const response = await fetch(
      buildBackendUrl("/accounts/admin/local-identity"),
      {
        method: "POST",
        headers: {
          cookie: sessionCookie,
          "content-type": "application/json",
        },
        body: JSON.stringify({
          name: privilegedPayload.name,
          email: privilegedPayload.email,
          plain_password: privilegedPayload.plain_password,
          profile: privilegedPayload.profile,
        }),
        cache: "no-store",
      },
    );
    const responsePayload = await response.json().catch(() => null);
    return NextResponse.json(responsePayload, { status: response.status });
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para provisionar a conta.",
      },
      { status: 502 },
    );
  }
}
