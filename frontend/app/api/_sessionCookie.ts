export const SESSION_COOKIE_NAME = "sgi_session";

export function extractSessionCookie(cookieHeader: string | null): string {
  if (!cookieHeader) {
    return "";
  }

  const sessionCookie = cookieHeader
    .split(";")
    .map((cookie) => cookie.trim())
    .find((cookie) => cookie.startsWith(`${SESSION_COOKIE_NAME}=`));

  return sessionCookie ?? "";
}
