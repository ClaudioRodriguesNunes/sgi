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

function validPath(path: string[]) {
  if (!path.length || path.some((segment) => !segment.trim())) return false;
  if (path.length === 2) return path[1] === "grades";
  if (path.length === 4) return path[1] === "grades" && ["successions", "succession-options"].includes(path[3]);
  if (path.length === 5) return path[1] === "grades" && path[3] === "successions";
  return path.length === 6
    && path[1] === "grades"
    && path[3] === "successions"
    && ["submit", "approve", "activate", "remove", "inactivate", "history"].includes(path[5]);
}

function backendPath(path: string[]) {
  return `/academic/validators/courses/${path.map(encodeURIComponent).join("/")}`;
}

export async function GET(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  if (!validPath(path)) return invalidPath("Caminho do catálogo do validador inválido.");
  return forwardValidatorRequest(
    request,
    backendPath(path),
  );
}

export async function POST(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  if (!validPath(path)) return invalidPath("Operação do catálogo do validador inválida.");
  const body = await readValidatorJsonBody(request);
  if (body === undefined) {
    return Response.json(
      { detail: { code: "INVALID_JSON", message: "Payload JSON inválido." } },
      { status: 400 },
    );
  }
  return forwardValidatorRequest(
    request,
    backendPath(path),
    { method: "POST", body: body ?? "", contentType: "application/json" },
  );
}

export async function PUT(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  if (!validPath(path)) return invalidPath("Atualização do catálogo do validador inválida.");
  const body = await readValidatorJsonBody(request);
  if (body === undefined) {
    return Response.json(
      { detail: { code: "INVALID_JSON", message: "Payload JSON inválido." } },
      { status: 400 },
    );
  }
  return forwardValidatorRequest(
    request,
    backendPath(path),
    { method: "PUT", body: body ?? "", contentType: "application/json" },
  );
}
