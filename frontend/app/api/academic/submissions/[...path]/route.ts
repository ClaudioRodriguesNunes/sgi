import { NextRequest } from "next/server";

import {
  forwardStudentRequest,
  MAX_BINARY_UPLOAD_BYTES,
  MAX_COMPLEMENT_BODY_BYTES,
  readJsonBody,
  readRequestBytes,
  RequestBodyTooLargeError,
} from "../../_studentProxy";

type RouteContext = { params: Promise<{ path: string[] }> };

async function forward(request: NextRequest, context: RouteContext, method: "GET" | "POST" | "PUT") {
  const { path } = await context.params;
  if (!path.length || path.some((segment) => !segment.trim())) {
    return Response.json({ detail: { code: "INVALID_PATH", message: "Caminho de Submissão inválido." } }, { status: 400 });
  }
  const backendPath = `/academic/submissions/${path.map(encodeURIComponent).join("/")}`;

  if (path.at(-1) === "evidence" && method === "POST") {
    let content: ArrayBuffer;
    try {
      content = await readRequestBytes(request, MAX_BINARY_UPLOAD_BYTES);
    } catch (error) {
      if (error instanceof RequestBodyTooLargeError) {
        return Response.json(
          { detail: { code: "PAYLOAD_TOO_LARGE", message: "O comprovante excede o limite de 2 MB." } },
          { status: 413 },
        );
      }
      throw error;
    }
    return forwardStudentRequest(request, backendPath, {
      method,
      body: content,
      contentType: request.headers.get("content-type") ?? undefined,
      filename: request.headers.get("x-sgi-filename") ?? "",
    });
  }

  let body: string | null | undefined;
  try {
    body = method === "GET"
      ? undefined
      : await readJsonBody(
        request,
        path.at(-1) === "complement" && method === "POST" ? MAX_COMPLEMENT_BODY_BYTES : undefined,
      );
  } catch (error) {
    if (error instanceof RequestBodyTooLargeError) {
      return Response.json(
        { detail: { code: "PAYLOAD_TOO_LARGE", message: "O payload do complemento excede o limite permitido." } },
        { status: 413 },
      );
    }
    throw error;
  }
  if (body === undefined && method !== "GET") {
    return Response.json({ detail: { code: "INVALID_JSON", message: "Payload JSON inválido." } }, { status: 400 });
  }
  return forwardStudentRequest(request, backendPath, {
    method,
    body: body ?? undefined,
    ifMatch: request.headers.get("if-match"),
  });
}

export function GET(request: NextRequest, context: RouteContext) {
  return forward(request, context, "GET");
}

export function POST(request: NextRequest, context: RouteContext) {
  return forward(request, context, "POST");
}

export function PUT(request: NextRequest, context: RouteContext) {
  return forward(request, context, "PUT");
}
