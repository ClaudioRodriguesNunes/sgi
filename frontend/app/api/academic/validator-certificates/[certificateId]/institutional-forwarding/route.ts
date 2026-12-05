import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{
    certificateId: string;
  }>;
};

type InstitutionalForwardingProxyPayload = {
  protocol_reference?: unknown;
  forwarded_at?: unknown;
};

type InstitutionalStatusProxyPayload = {
  status?: unknown;
};

export async function POST(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { certificateId } = await context.params;
  const payload: unknown = await request.json().catch(() => null);
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return NextResponse.json(
      { detail: "Payload JSON inválido para encaminhamento institucional." },
      { status: 400 },
    );
  }

  const forwardingPayload = payload as InstitutionalForwardingProxyPayload;
  const body = JSON.stringify({
    protocol_reference: forwardingPayload.protocol_reference,
    forwarded_at: forwardingPayload.forwarded_at,
  });

  let response: Response;
  try {
    response = await fetch(
      buildBackendUrl(
        `/academic/validator-certificates/${encodeURIComponent(
          certificateId,
        )}/institutional-forwarding`,
      ),
      {
        method: "POST",
        headers: {
          cookie: sessionCookie,
          "content-type": "application/json",
        },
        body,
        cache: "no-store",
      },
    );
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para registrar o encaminhamento institucional.",
      },
      { status: 502 },
    );
  }

  const responsePayload = await response.json().catch(() => null);
  return NextResponse.json(responsePayload, { status: response.status });
}

export async function PATCH(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { certificateId } = await context.params;
  const payload: unknown = await request.json().catch(() => null);
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return NextResponse.json(
      { detail: "Payload JSON inválido para status institucional." },
      { status: 400 },
    );
  }

  const statusPayload = payload as InstitutionalStatusProxyPayload;
  const body = JSON.stringify({
    status: statusPayload.status,
  });

  let response: Response;
  try {
    response = await fetch(
      buildBackendUrl(
        `/academic/validator-certificates/${encodeURIComponent(
          certificateId,
        )}/institutional-forwarding`,
      ),
      {
        method: "PATCH",
        headers: {
          cookie: sessionCookie,
          "content-type": "application/json",
        },
        body,
        cache: "no-store",
      },
    );
  } catch {
    return NextResponse.json(
      {
        detail:
          "Não foi possível alcançar o backend do SGI para atualizar o status institucional.",
      },
      { status: 502 },
    );
  }

  const responsePayload = await response.json().catch(() => null);
  return NextResponse.json(responsePayload, { status: response.status });
}
