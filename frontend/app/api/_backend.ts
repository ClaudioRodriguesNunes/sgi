export const backendBaseUrl =
  process.env.SGI_BACKEND_URL ??
  process.env.NEXT_PUBLIC_SGI_API_BASE_URL ??
  "http://127.0.0.1:8000";

export function buildBackendUrl(path: string): string {
  return `${backendBaseUrl.replace(/\/$/, "")}${path}`;
}
