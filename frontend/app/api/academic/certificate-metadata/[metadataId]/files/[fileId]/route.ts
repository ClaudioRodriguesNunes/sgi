import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../../_backend";
import { extractSessionCookie } from "../../../../../_sessionCookie";

type RouteContext = { params: Promise<{ metadataId: string; fileId: string }> };

export async function DELETE(request: NextRequest, context: RouteContext) {
  const { metadataId, fileId } = await context.params;
  const ifMatch = request.headers.get("if-match");
  if (!ifMatch) {
    return NextResponse.json(
      { detail: { code: "PRECONDITION_REQUIRED", message: "Informe If-Match para remover o anexo." } },
      { status: 428 },
    );
  }
  const response = await fetch(
    buildBackendUrl(`/academic/certificate-metadata/${encodeURIComponent(metadataId)}/files/${encodeURIComponent(fileId)}`),
    {
      method: "DELETE",
      headers: {
        cookie: extractSessionCookie(request.headers.get("cookie")),
        "If-Match": ifMatch,
      },
      cache: "no-store",
    },
  );
  if (response.status === 204) {
    return new NextResponse(null, { status: 204, headers: { ETag: response.headers.get("etag") ?? "" } });
  }
  return NextResponse.json(await response.json().catch(() => null), { status: response.status });
}

export async function GET(request: NextRequest, context: RouteContext) {
  const { metadataId, fileId } = await context.params;
  const response = await fetch(
    buildBackendUrl(`/academic/certificate-metadata/${encodeURIComponent(metadataId)}/files/${encodeURIComponent(fileId)}`),
    { headers: { cookie: extractSessionCookie(request.headers.get("cookie")) }, cache: "no-store" },
  );
  return new NextResponse(response.body, { status: response.status, headers: response.headers });
}
