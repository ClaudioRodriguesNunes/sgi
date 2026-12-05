import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../../../_backend";
import { extractSessionCookie } from "../../../../../../_sessionCookie";

type RouteContext = { params: Promise<{ metadataId: string; fileId: string }> };

export async function POST(request: NextRequest, context: RouteContext) {
  const { metadataId, fileId } = await context.params;
  const ifMatch = request.headers.get("if-match");
  if (!ifMatch) {
    return NextResponse.json(
      { detail: { code: "PRECONDITION_REQUIRED", message: "Informe If-Match para solicitar o OCR." } },
      { status: 428 },
    );
  }
  const response = await fetch(
    buildBackendUrl(`/academic/certificate-metadata/${encodeURIComponent(metadataId)}/files/${encodeURIComponent(fileId)}/ocr`),
    {
      method: "POST",
      headers: {
        cookie: extractSessionCookie(request.headers.get("cookie")),
        "If-Match": ifMatch,
      },
      cache: "no-store",
      signal: request.signal,
    },
  );
  return NextResponse.json(await response.json().catch(() => null), { status: response.status });
}
