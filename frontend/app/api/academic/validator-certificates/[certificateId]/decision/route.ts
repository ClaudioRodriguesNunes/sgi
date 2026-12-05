import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{
    certificateId: string;
  }>;
};

type DecisionProxyPayload = {
  decision?: unknown;
  homologated_hours?: unknown;
  justification?: unknown;
  final_category_id?: unknown;
  final_subtype?: unknown;
};

export async function POST(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { certificateId } = await context.params;
  const payload: unknown = await request.json().catch(() => null);
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return NextResponse.json(
      { detail: "Payload JSON inválido para decisão docente." },
      { status: 400 },
    );
  }
  const decisionPayload = payload as DecisionProxyPayload;
  const body = JSON.stringify({
    decision: decisionPayload.decision,
    homologated_hours: decisionPayload.homologated_hours,
    justification: decisionPayload.justification,
    final_category_id: decisionPayload.final_category_id,
    final_subtype: decisionPayload.final_subtype,
  });

  let response: Response;
  try {
    response = await fetch(
      buildBackendUrl(
        `/academic/validator-certificates/${encodeURIComponent(
          certificateId,
        )}/decision`,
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
          "Não foi possível alcançar o backend do SGI para registrar a decisão docente.",
      },
      { status: 502 },
    );
  }

  const responsePayload = await response.json().catch(() => null);
  return NextResponse.json(responsePayload, { status: response.status });
}
