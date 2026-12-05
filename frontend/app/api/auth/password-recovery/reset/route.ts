import { NextResponse } from "next/server";

import { buildBackendUrl } from "../../../_backend";

export async function POST(request: Request) {
  const payload = await request.json();

  try {
    const response = await fetch(buildBackendUrl("/auth/password-recovery/reset"), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        token: payload.token,
        plain_password: payload.plain_password,
      }),
    });

    const responseBody = await response.json().catch(() => null);
    return NextResponse.json(responseBody, { status: response.status });
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para redefinir a senha.",
      },
      { status: 502 },
    );
  }
}
