import { NextRequest } from "next/server";

import {
  forwardValidatorRequest,
  readValidatorJsonBody,
} from "../../../../_validatorProxy";

type RouteContext = { params: Promise<{ requestId: string }> };

export async function POST(request: NextRequest, context: RouteContext) {
  const { requestId } = await context.params;
  if (!requestId.trim()) {
    return Response.json(
      { detail: { code: "INVALID_PATH", message: "Solicitação de migração inválida." } },
      { status: 400 },
    );
  }
  const body = await readValidatorJsonBody(request);
  if (body === undefined) {
    return Response.json(
      { detail: { code: "INVALID_JSON", message: "Payload JSON inválido." } },
      { status: 400 },
    );
  }
  return forwardValidatorRequest(
    request,
    `/academic/validators/migrations/${encodeURIComponent(requestId)}/decision`,
    { method: "POST", body: body ?? "", contentType: "application/json" },
  );
}
