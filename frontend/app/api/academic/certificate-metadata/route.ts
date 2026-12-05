import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../_backend";
import { extractSessionCookie } from "../../_sessionCookie";

export async function GET(request: NextRequest) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const response = await fetch(
    buildBackendUrl("/academic/certificate-metadata/options"),
    {
      headers: {
        cookie: sessionCookie,
      },
      cache: "no-store",
    },
  );

  const payload = await response.json().catch(() => null);
  return NextResponse.json(payload, { status: response.status });
}

export async function POST(request: NextRequest) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const body = await request.json().catch(() => null);

  const response = await fetch(buildBackendUrl("/academic/certificate-metadata"), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      cookie: sessionCookie,
    },
    body: JSON.stringify(body),
    cache: "no-store",
  });

  const payload = await response.json().catch(() => null);
  return NextResponse.json(payload, { status: response.status });
}
