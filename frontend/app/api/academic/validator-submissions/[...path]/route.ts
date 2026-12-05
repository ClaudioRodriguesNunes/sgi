import { NextRequest } from "next/server";

import {
  forwardValidatorRequest,
  readValidatorJsonBody,
} from "../../_validatorProxy";

type RouteContext = { params: Promise<{ path: string[] }> };

function invalidPath(message: string) {
  return Response.json(
    { detail: { code: "INVALID_PATH", message } },
    { status: 400 },
  );
}

export async function GET(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  if (!path.length || path.some((segment) => !segment.trim())) {
    return invalidPath("Caminho de Submissão inválido.");
  }

  const encoded = path.map(encodeURIComponent);
  const isDetail = path.length === 1;
  const isCollection = path.length === 2 &&
    ["evidence", "timeline", "snapshots", "complement-requests"].includes(path[1]);
  const isEvidence = path.length === 3 && path[1] === "evidence";
  if (!isDetail && !isCollection && !isEvidence) {
    return invalidPath("Operação de Submissão não disponível.");
  }

  return forwardValidatorRequest(
    request,
    `/academic/validator-submissions/${encoded.join("/")}`,
  );
}

export async function POST(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  if (
    path.length !== 2 ||
    !path[0].trim() ||
    !["review", "request-information", "decision"].includes(path[1])
  ) {
    return invalidPath("Operação de Submissão não disponível.");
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
    `/academic/validator-submissions/${path.map(encodeURIComponent).join("/")}`,
    {
      method: "POST",
      body: body ?? "",
      contentType: "application/json",
      ifMatch: request.headers.get("if-match"),
    },
  );
}
