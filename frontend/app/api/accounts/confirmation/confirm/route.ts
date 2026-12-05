import { NextResponse } from "next/server";
import { buildBackendUrl } from "../../../_backend";
import { trustedProxyChainHeaders } from "../../../_proxyOrigin";

export async function POST(request: Request) {
  const payload = await request.json();
  try {
    const response = await fetch(buildBackendUrl("/accounts/confirmation/confirm"), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...trustedProxyChainHeaders(request),
      },
      body: JSON.stringify({ token: payload.token }),
    });
    const body = await response.json().catch(() => ({ message: "A solicitação foi processada." }));
    return NextResponse.json(body, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Não foi possível alcançar o backend do SGI." }, { status: 502 });
  }
}
