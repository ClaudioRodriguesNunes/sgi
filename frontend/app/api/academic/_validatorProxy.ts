import { NextRequest, NextResponse } from "next/server";

import { buildBackendUrl } from "../_backend";
import { extractSessionCookie } from "../_sessionCookie";

type ValidatorForwardOptions = {
  method?: "GET" | "POST" | "PUT";
  body?: string;
  contentType?: string;
  includeSearch?: boolean;
  ifMatch?: string | null;
};

const RELAY_HEADERS = [
  "cache-control",
  "content-disposition",
  "content-length",
  "content-type",
  "etag",
  "last-modified",
  "x-content-type-options",
];

function copyRelayHeaders(source: Headers): Headers {
  const headers = new Headers({ "cache-control": "no-store" });
  for (const name of RELAY_HEADERS) {
    const value = source.get(name);
    if (value) headers.set(name, value);
  }
  return headers;
}

function unavailableResponse() {
  return NextResponse.json(
    {
      detail: {
        code: "BACKEND_UNAVAILABLE",
        message: "Não foi possível alcançar o backend do SGI.",
      },
    },
    { status: 502, headers: { "cache-control": "no-store" } },
  );
}

export async function relayValidatorResponse(response: Response) {
  return new NextResponse(await response.arrayBuffer(), {
    status: response.status,
    headers: copyRelayHeaders(response.headers),
  });
}

export async function forwardValidatorRequest(
  request: NextRequest,
  backendPath: string,
  options: ValidatorForwardOptions = {},
) {
  const headers: Record<string, string> = {
    cookie: extractSessionCookie(request.headers.get("cookie")),
  };
  if (options.contentType) headers["content-type"] = options.contentType;
  if (options.ifMatch) headers["if-match"] = options.ifMatch;

  const search = options.includeSearch ? request.nextUrl.search : "";
  try {
    const response = await fetch(buildBackendUrl(`${backendPath}${search}`), {
      method: options.method ?? "GET",
      headers,
      body: options.body,
      cache: "no-store",
    });
    return relayValidatorResponse(response);
  } catch {
    return unavailableResponse();
  }
}

export async function readValidatorJsonBody(request: NextRequest) {
  try {
    const raw = await request.text();
    if (!raw.trim()) return null;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return undefined;
    }
    return JSON.stringify(parsed);
  } catch {
    return undefined;
  }
}
