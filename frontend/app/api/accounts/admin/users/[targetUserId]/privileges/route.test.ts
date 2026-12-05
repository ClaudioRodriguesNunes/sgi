import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET, PATCH } from "./route";

const context = {
  params: Promise.resolve({ targetUserId: "admin alvo/1" }),
};

describe("administrative privileges proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("consulta estado, preserva sessão focal e propaga ETag", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers({ etag: '"7"' }),
      json: vi.fn().mockResolvedValue({ user_id: "admin alvo/1", version: 7 }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/privileges", {
      headers: { cookie: "sgi_session=sessao-admin; outro=descartado" },
    });

    const response = await GET(request, context);

    expect(response.status).toBe(200);
    expect(response.headers.get("etag")).toBe('"7"');
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/accounts/admin/users/admin%20alvo%2F1/privileges",
      {
        method: "GET",
        headers: { cookie: "sgi_session=sessao-admin" },
        body: undefined,
        cache: "no-store",
      },
    );
  });

  it("encaminha comando e If-Match sem reinterpretar conflito", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 412,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({
        detail: {
          code: "ADMINISTRATIVE_VERSION_CONFLICT",
          message: "Estado alterado.",
        },
      }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const command = {
      operation: "GRANT",
      kind: "COURSE",
      value: "curso-1",
      can_parameterize_rules: true,
    };
    const request = new NextRequest("http://localhost/api/privileges", {
      method: "PATCH",
      headers: {
        cookie: "sgi_session=sessao-admin",
        "content-type": "application/json",
        "if-match": '"7"',
      },
      body: JSON.stringify(command),
    });

    const response = await PATCH(request, context);

    expect(response.status).toBe(412);
    await expect(response.json()).resolves.toEqual({
      detail: {
        code: "ADMINISTRATIVE_VERSION_CONFLICT",
        message: "Estado alterado.",
      },
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/accounts/admin/users/admin%20alvo%2F1/privileges",
      {
        method: "PATCH",
        headers: {
          cookie: "sgi_session=sessao-admin",
          "content-type": "application/json",
          "if-match": '"7"',
        },
        body: JSON.stringify(command),
        cache: "no-store",
      },
    );
  });

  it("encaminha explicitamente a reversão do flag de parametrização", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers({ etag: '"8"' }),
      json: vi.fn().mockResolvedValue({ user_id: "admin alvo/1", version: 8 }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const command = {
      operation: "GRANT",
      kind: "COURSE",
      value: "curso-1",
      can_parameterize_rules: false,
    };
    const request = new NextRequest("http://localhost/api/privileges", {
      method: "PATCH",
      headers: {
        cookie: "sgi_session=sessao-admin",
        "content-type": "application/json",
        "if-match": '"7"',
      },
      body: JSON.stringify(command),
    });

    const response = await PATCH(request, context);

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/accounts/admin/users/admin%20alvo%2F1/privileges",
      expect.objectContaining({ body: JSON.stringify(command) }),
    );
  });

  it("recusa mutação sem precondição antes de chamar o backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/privileges", {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ operation: "GRANT" }),
    });

    const response = await PATCH(request, context);

    expect(response.status).toBe(428);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
