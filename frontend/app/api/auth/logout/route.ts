import { NextResponse } from "next/server";

import { buildBackendUrl } from "../../_backend";
import { extractSessionCookie } from "../../_sessionCookie";

export async function POST(request: Request) {
  try {
    const response = await fetch(buildBackendUrl("/auth/logout"), {
      method: "POST",
      headers: {
        cookie: extractSessionCookie(request.headers.get("cookie")),
      },
      cache: "no-store",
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
        detail: "Não foi possível alcançar o backend do SGI para encerrar a sessão.",
      },
      { status: 502 },
    );
  }
}
