import { NextRequest } from "next/server";

import {
  forwardValidatorRequest,
  readValidatorJsonBody,
} from "../../../../_validatorProxy";

type RouteContext = { params: Promise<{ bindingId: string }> };

export async function POST(request: NextRequest, context: RouteContext) {
  const { bindingId } = await context.params;
  if (!bindingId.trim()) {
    return Response.json(
      { detail: { code: "INVALID_PATH", message: "Vínculo inválido." } },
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
    `/academic/validators/bindings/${encodeURIComponent(bindingId)}/decision`,
    { method: "POST", body: body ?? "", contentType: "application/json" },
  );
}
