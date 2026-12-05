import { NextRequest } from "next/server";

import { forwardStudentRequest, readJsonBody } from "../_studentProxy";

export async function GET(request: NextRequest) {
  return forwardStudentRequest(request, "/academic/migrations", { method: "GET" });
}

export async function POST(request: NextRequest) {
  const body = await readJsonBody(request);
  if (body === undefined) {
    return Response.json({ detail: { code: "INVALID_JSON", message: "Payload JSON inválido." } }, { status: 400 });
  }
  return forwardStudentRequest(request, "/academic/migrations", { method: "POST", body: body ?? "" });
}
