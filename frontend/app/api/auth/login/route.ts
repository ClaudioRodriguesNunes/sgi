import { NextResponse } from "next/server";

import { buildBackendUrl } from "../../_backend";

export async function POST(request: Request) {
  const payload = await request.json();

  try {
    const response = await fetch(buildBackendUrl("/auth/login"), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        email: payload.email,
        plain_password: payload.plain_password,
      }),
    });

    const responseBody = await response.json().catch(() => null);
    const nextResponse = NextResponse.json(responseBody, { status: response.status });
    const setCookie = response.headers.get("set-cookie");

    if (setCookie) {
      nextResponse.headers.set("set-cookie", setCookie);
    }

    return nextResponse;
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para autenticar a conta local.",
      },
      { status: 502 },
    );
  }
}
