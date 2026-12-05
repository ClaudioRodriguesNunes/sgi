import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET, POST, PUT } from "./route";

const context = (path: string[]) => ({ params: Promise.resolve({ path }) });

describe("validator catalog BFF contract", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha listagem de Grades com o segmento backend courses e a sessão", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify([{ grade_id: "grade-1" }]), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(
      new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades", {
        headers: { cookie: "other=x; sgi_session=session-1" },
      }),
      context(["course-1", "grades"]),
    );

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validators/courses/course-1/grades",
      expect.objectContaining({ method: "GET", headers: { cookie: "sgi_session=session-1" }, cache: "no-store" }),
    );
  });

  it("encaminha criação, atualização e histórico sem abrir rota genérica", async () => {
    const fetchMock = vi.fn().mockImplementation(() => new Response("{}", { status: 200, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const payload = JSON.stringify({ target_grade_id: "grade-2", effective_from: "2026-01-01", source_reference: "Ref" });

    await POST(
      new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades/grade-1/successions", {
        method: "POST", headers: { cookie: "sgi_session=session-1", "content-type": "application/json" }, body: payload,
      }),
      context(["course-1", "grades", "grade-1", "successions"]),
    );
    await PUT(
      new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades/grade-1/successions/s-1", {
        method: "PUT", headers: { cookie: "sgi_session=session-1", "content-type": "application/json" }, body: JSON.stringify({ ...JSON.parse(payload), expected_state_version: 1 }),
      }),
      context(["course-1", "grades", "grade-1", "successions", "s-1"]),
    );

    expect(fetchMock).toHaveBeenNthCalledWith(1, "http://127.0.0.1:8000/academic/validators/courses/course-1/grades/grade-1/successions", expect.objectContaining({ method: "POST", body: payload }));
    expect(fetchMock).toHaveBeenNthCalledWith(2, "http://127.0.0.1:8000/academic/validators/courses/course-1/grades/grade-1/successions/s-1", expect.objectContaining({ method: "PUT" }));
  });

  it("preserva actor_user_id no histórico encaminhado pelo BFF same-origin", async () => {
    const events = [{ event_id: "event-1", event_type: "CREATED", actor_user_id: "validator-1" }];
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(events), { status: 200, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(
      new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades/grade-1/successions/s-1/history", { headers: { cookie: "sgi_session=session-1" } }),
      context(["course-1", "grades", "grade-1", "successions", "s-1", "history"]),
    );

    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual(events);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validators/courses/course-1/grades/grade-1/successions/s-1/history",
      expect.objectContaining({ method: "GET", headers: { cookie: "sgi_session=session-1" }, cache: "no-store" }),
    );
  });

  it("rejeita caminho incompleto e JSON inválido sem chamar o backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const invalidPath = await GET(new NextRequest("http://localhost/api/academic/validator-catalog/course-1"), context(["course-1"]));
    const invalidJson = await POST(
      new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades", { method: "POST", body: "{", headers: { "content-type": "application/json" } }),
      context(["course-1", "grades"]),
    );

    expect(invalidPath.status).toBe(400);
    expect(invalidJson.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([400, 403, 404, 409, 412])("preserva status de erro %s do endpoint", async (status) => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { code: `STATUS_${status}` } }), { status, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades/grade-1/successions/s-1/history"), context(["course-1", "grades", "grade-1", "successions", "s-1", "history"]));

    expect(response.status).toBe(status);
  });

  it("rejeita rota desconhecida antes do backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(new NextRequest("http://localhost/api/academic/validator-catalog/course-1/unknown"), context(["course-1", "unknown"]));

    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("encaminha a ativação material pelo endpoint explícito", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}", { status: 200, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades/grade-1/successions/s-1/activate", {
        method: "POST",
        headers: { cookie: "sgi_session=session-1", "content-type": "application/json" },
        body: JSON.stringify({ expected_state_version: 3 }),
      }),
      context(["course-1", "grades", "grade-1", "successions", "s-1", "activate"]),
    );

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/validators/courses/course-1/grades/grade-1/successions/s-1/activate",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ expected_state_version: 3 }) }),
    );
  });

  it("preserva erros de autorização/precondição do backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { code: "VERSION_OR_UNIQUENESS_CONFLICT" } }), { status: 412, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const response = await GET(new NextRequest("http://localhost/api/academic/validator-catalog/course-1/grades/grade-1/successions/s-1/history"), context(["course-1", "grades", "grade-1", "successions", "s-1", "history"]));

    expect(response.status).toBe(412);
    await expect(response.json()).resolves.toEqual({ detail: { code: "VERSION_OR_UNIQUENESS_CONFLICT" } });
  });
});
