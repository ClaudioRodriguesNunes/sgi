import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../../../_backend";
import { extractSessionCookie } from "../../../../_sessionCookie";

type RouteContext = {
  params: Promise<{
    certificateId: string;
  }>;
};

function copyHeader(
  source: Headers,
  target: Headers,
  headerName: string,
) {
  const value = source.get(headerName);
  if (value) {
    target.set(headerName, value);
  }
}

export async function GET(request: NextRequest, context: RouteContext) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const { certificateId } = await context.params;

  const response = await fetch(
    buildBackendUrl(
      `/academic/validator-certificates/${encodeURIComponent(certificateId)}/file`,
    ),
    {
      headers: {
        cookie: sessionCookie,
      },
      cache: "no-store",
    },
  );

  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    return NextResponse.json(payload, { status: response.status });
  }

  const headers = new Headers();
  copyHeader(response.headers, headers, "content-type");
  copyHeader(response.headers, headers, "content-length");
  copyHeader(response.headers, headers, "content-disposition");
  copyHeader(response.headers, headers, "cache-control");
  copyHeader(response.headers, headers, "x-content-type-options");

  return new NextResponse(await response.arrayBuffer(), {
    status: response.status,
    headers,
  });
}
