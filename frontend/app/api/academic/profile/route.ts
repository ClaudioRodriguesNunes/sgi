import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../../_backend";
import { extractSessionCookie } from "../../_sessionCookie";

export async function GET(request: NextRequest) {
  return proxyAcademicProfile(request);
}

export async function PUT(request: NextRequest) {
  const body = await request.text();
  return proxyAcademicProfile(request, {
    method: "PUT",
    body,
  });
}

async function proxyAcademicProfile(
  request: NextRequest,
  init: { method?: string; body?: string } = {},
) {
  const sessionCookie = extractSessionCookie(request.headers.get("cookie"));
  const response = await fetch(buildBackendUrl("/academic/profile"), {
    method: init.method ?? "GET",
    headers: {
      cookie: sessionCookie,
      ...(init.body ? { "Content-Type": "application/json" } : {}),
    },
    body: init.body,
    cache: "no-store",
  });

  const payload = await response.json().catch(() => null);
  return NextResponse.json(payload, { status: response.status });
}
