export type ApiErrorCode =
  | "VERSION_CONFLICT"
  | "UNIQUE_CONFLICT"
  | "DOMAIN_CONFLICT"
  | "FORBIDDEN"
  | "NOT_FOUND"
  | "INVALID_CATALOG"
  | string;

export class AcademicCatalogRequestError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: ApiErrorCode | null = null,
  ) {
    super(message);
    this.name = "AcademicCatalogRequestError";
  }
}

function readDetail(payload: unknown): { message: string | null; code: ApiErrorCode | null } {
  if (!payload || typeof payload !== "object" || !("detail" in payload)) {
    return { message: null, code: null };
  }
  const value = payload.detail;
  if (typeof value === "string") return { message: value, code: null };
  if (value && typeof value === "object") {
    const detail = value as { message?: unknown; code?: unknown };
    return {
      message: typeof detail.message === "string" ? detail.message : null,
      code: typeof detail.code === "string" ? detail.code : null,
    };
  }
  return { message: null, code: null };
}

export function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

export async function requestCatalogJson<T>(path: string, init?: RequestInit): Promise<T> {
  return requestJson<T>(`/sgi/api/academic/catalog/${path}`, init);
}

export async function requestAdminCatalogJson<T>(path: string, init?: RequestInit): Promise<T> {
  return requestJson<T>(`/sgi/api/academic/admin/${path}`, init);
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { ...init, cache: "no-store" });
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = readDetail(payload);
    throw new AcademicCatalogRequestError(
      detail.message ?? "Não foi possível concluir a operação do catálogo.",
      response.status,
      detail.code,
    );
  }
  return payload as T;
}

export function ifMatch(version: number): HeadersInit {
  return { "if-match": `"${version}"` };
}

export function catalogErrorFeedback(error: unknown): { kind: "warning" | "error"; message: string } {
  if (error instanceof AcademicCatalogRequestError) {
    if (error.code === "VERSION_CONFLICT" || error.status === 412) {
      return { kind: "warning", message: "Conflito de versão: o catálogo mudou. Recarregue o estado antes de reenviar." };
    }
    if (error.code === "UNIQUE_CONFLICT") {
      return { kind: "error", message: `Conflito de unicidade: ${error.message}` };
    }
    if (error.code === "DOMAIN_CONFLICT") {
      return { kind: "error", message: `Conflito de domínio: ${error.message}` };
    }
    if (error.code === "FORBIDDEN" || error.status === 403) {
      return { kind: "error", message: `Ação não autorizada para este perfil/Curso: ${error.message}` };
    }
  }
  return { kind: "error", message: errorMessage(error, "Falha inesperada no catálogo.") };
}
