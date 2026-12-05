import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GET, POST, PUT } from "./route";

describe("academic catalog admin proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("encaminha sessão, caminho, payload e precondição", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers({ etag: '"2"' }),
      json: vi.fn().mockResolvedValue({ course_id: "course-1", version: 2 }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1", {
      method: "PUT",
      headers: {
        cookie: "outro=valor; sgi_session=sessao-admin",
        "content-type": "application/json",
        "if-match": '"1"',
      },
      body: JSON.stringify({ name: "Curso", code: "OV8" }),
    });

    const response = await PUT(request, { params: Promise.resolve({ path: ["courses", "course-1"] }) });

    expect(response.status).toBe(200);
    expect(response.headers.get("etag")).toBe('"2"');
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1",
      {
        method: "PUT",
        headers: {
          cookie: "sgi_session=sessao-admin",
          "if-match": '"1"',
          "content-type": "application/json",
        },
        body: JSON.stringify({ name: "Curso", code: "OV8" }),
        cache: "no-store",
      },
    );
  });

  it("encaminha ativação de curso sem corpo e preserva If-Match", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers({ etag: '"3"' }),
      json: vi.fn().mockResolvedValue({ course_id: "course-1", active: true, version: 3 }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/activate", {
      method: "POST",
      headers: {
        cookie: "outro=valor; sgi_session=sessao-admin",
        "if-match": '"2"',
      },
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "activate"] }) });

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1/activate",
      {
        method: "POST",
        headers: {
          cookie: "sgi_session=sessao-admin",
          "if-match": '"2"',
        },
        body: undefined,
        cache: "no-store",
      },
    );
  });

  it("encaminha ativação de requisito AC sem payload mesmo com stream vazio", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ requirement_id: "requirement-1", active: true }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades/grade-1/requirements/requirement-1/activate", {
      method: "POST",
      headers: {
        cookie: "sgi_session=sessao-admin",
        "content-type": "application/json",
        "if-match": '"1"',
      },
      body: new ReadableStream({ start(controller) { controller.close(); } }),
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades", "grade-1", "requirements", "requirement-1", "activate"] }) });

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1/grades/grade-1/requirements/requirement-1/activate",
      {
        method: "POST",
        headers: { cookie: "sgi_session=sessao-admin", "if-match": '"1"' },
        body: undefined,
        cache: "no-store",
      },
    );
  });

  it("mantém POST com JSON válido", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ ok: true }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ name: "Grade" }),
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades"] }) });

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1/grades",
      expect.objectContaining({
        method: "POST",
        headers: { cookie: "", "content-type": "application/json" },
        body: JSON.stringify({ name: "Grade" }),
      }),
    );
  });

  it("encaminha POST com Content-Type JSON e conteúdo vazio sem fabricar payload", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ ok: true }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: new ReadableStream({ start(controller) { controller.close(); } }),
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades"] }) });

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1/grades",
      expect.objectContaining({ method: "POST", headers: { cookie: "" }, body: undefined, cache: "no-store" }),
    );
  });

  it("encaminha criação de requisito AC e preserva erro do backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 400,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ detail: "Requisito inválido." }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades/grade-1/requirements", {
      method: "POST",
      headers: { cookie: "sgi_session=sessao-admin", "content-type": "application/json" },
      body: JSON.stringify({ nature: "AC", required_hours: 32, mandatory: true }),
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades", "grade-1", "requirements"] }) });

    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({ detail: "Requisito inválido." });
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1/grades/grade-1/requirements",
      expect.objectContaining({
        method: "POST",
        headers: { cookie: "sgi_session=sessao-admin", "content-type": "application/json" },
        body: JSON.stringify({ nature: "AC", required_hours: 32, mandatory: true }),
        cache: "no-store",
      }),
    );
  });

  it("rejeita POST com JSON malformado sem chamar o backend", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: "{\"name\":",
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades"] }) });

    expect(response.status).toBe(400);
    await expect(response.json()).resolves.toEqual({ detail: "Payload JSON inválido." });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("preserva detail.code do conflito do catálogo", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 409,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ detail: { code: "UNIQUE_CONFLICT", message: "AC duplicada." } }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades/grade-1/activities", {
      method: "POST",
      headers: { cookie: "sgi_session=sessao-admin", "content-type": "application/json" },
      body: JSON.stringify({ name: "AC duplicada", required_hours: 20 }),
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades", "grade-1", "activities"] }) });

    expect(response.status).toBe(409);
    await expect(response.json()).resolves.toEqual({ detail: { code: "UNIQUE_CONFLICT", message: "AC duplicada." } });
  });

  it("encaminha configuração de sucessão pelo BFF same-origin", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      status: 201,
      headers: new Headers(),
      json: vi.fn().mockResolvedValue({ succession_id: "succession-1", active: true }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades/grade-1/successions", {
      method: "POST",
      headers: { cookie: "sgi_session=sessao-admin", "content-type": "application/json" },
      body: JSON.stringify({ target_grade_id: "grade-2", effective_from: "2026-01-01", source_reference: "Resolução sintética" }),
    });

    const response = await POST(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades", "grade-1", "successions"] }) });

    expect(response.status).toBe(201);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1/grades/grade-1/successions",
      expect.objectContaining({
        method: "POST",
        headers: { cookie: "sgi_session=sessao-admin", "content-type": "application/json" },
        body: JSON.stringify({ target_grade_id: "grade-2", effective_from: "2026-01-01", source_reference: "Resolução sintética" }),
        cache: "no-store",
      }),
    );
  });

  it("preserva a autoria do histórico no retorno do BFF same-origin", async () => {
    const events = [{ event_id: "event-1", event_type: "CREATED", actor_user_id: "admin-1" }];
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      headers: new Headers({ "content-type": "application/json" }),
      json: vi.fn().mockResolvedValue(events),
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = new NextRequest("http://localhost/api/academic/admin/courses/course-1/grades/grade-1/successions/succession-1/history", {
      headers: { cookie: "sgi_session=sessao-admin" },
    });

    const response = await GET(request, { params: Promise.resolve({ path: ["courses", "course-1", "grades", "grade-1", "successions", "succession-1", "history"] }) });

    expect(response.status).toBe(200);
    await expect(response.json()).resolves.toEqual(events);
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/academic/admin/courses/course-1/grades/grade-1/successions/succession-1/history",
      expect.objectContaining({ method: "GET", headers: { cookie: "sgi_session=sessao-admin" }, cache: "no-store" }),
    );
  });
});
