import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET } from "./route";

describe("OV2-06 mediated CSV download BFF", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("preserva stream e somente cabeçalhos seguros de download", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("a,b\r\n1,2\r\n", {
      status: 200,
      headers: {
        "content-type": "text/csv; charset=utf-8",
        "content-disposition": "attachment; filename=\"pending-validation-2026-10-12T120000Z.csv\"",
        "x-content-type-options": "nosniff",
        "cache-control": "private, no-store",
        "x-internal-storage-path": "forbidden",
      },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/reports/exports/task%201/download", {
      headers: { cookie: "sgi_session=session-safe" },
    });

    const response = await GET(request, { params: Promise.resolve({ taskId: "task 1" }) });

    expect(response.status).toBe(200);
    await expect(response.text()).resolves.toBe("a,b\r\n1,2\r\n");
    expect(response.headers.get("content-disposition")).toContain("attachment");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("x-internal-storage-path")).toBeNull();
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/reports/exports/task%201/download",
      expect.objectContaining({ headers: { cookie: "sgi_session=session-safe" }, cache: "no-store" }),
    );
  });
});
