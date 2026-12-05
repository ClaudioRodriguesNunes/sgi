export function trustedProxyChainHeaders(request: Request): Record<string, string> {
  const forwardedFor = request.headers.get("x-forwarded-for")?.trim();
  if (!forwardedFor) return {};

  // The backend validates the complete chain against its explicit trusted
  // proxy allow-list. X-Real-IP is intentionally not forwarded: it cannot
  // represent a multi-hop chain and is not authoritative at the BFF.
  return { "X-Forwarded-For": forwardedFor };
}
