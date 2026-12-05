import { NextRequest } from "next/server";

import { forwardStudentRequest, readJsonBody } from "../_studentProxy";

export function GET(request: NextRequest) {
  return forwardStudentRequest(request, "/academic/binding");
}

export async function POST(request: NextRequest) {
  const body = await readJsonBody(request);
  if (body === undefined) {
    return Response.json({ detail: { code: "INVALID_JSON", message: "Payload JSON inválido." } }, { status: 400 });
  }
  return forwardStudentRequest(request, "/academic/binding", { method: "POST", body: body ?? "" });
}
