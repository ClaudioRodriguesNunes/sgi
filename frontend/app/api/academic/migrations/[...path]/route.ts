import { NextRequest } from "next/server";

import { forwardStudentRequest, readJsonBody } from "../../_studentProxy";

type RouteContext = { params: Promise<{ path: string[] }> };

async function forward(request: NextRequest, context: RouteContext, method: "GET" | "POST") {
  const { path } = await context.params;
  if (!path.length || path.some((segment) => !segment.trim())) {
    return Response.json({ detail: { code: "INVALID_PATH", message: "Caminho de migração inválido." } }, { status: 400 });
  }
  const body = method === "POST" ? await readJsonBody(request) : undefined;
  if (body === undefined && method === "POST") {
    return Response.json({ detail: { code: "INVALID_JSON", message: "Payload JSON inválido." } }, { status: 400 });
  }
  return forwardStudentRequest(
    request,
    `/academic/migrations/${path.map(encodeURIComponent).join("/")}`,
    { method, body: method === "POST" ? body ?? "" : undefined },
  );
}

export function GET(request: NextRequest, context: RouteContext) {
  return forward(request, context, "GET");
}

export function POST(request: NextRequest, context: RouteContext) {
  return forward(request, context, "POST");
}
