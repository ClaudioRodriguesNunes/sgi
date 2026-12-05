import { describe, expect, it } from "vitest";

import { trustedProxyChainHeaders } from "./_proxyOrigin";

describe("trustedProxyChainHeaders", () => {
  it("encaminha somente X-Forwarded-For para validação da cadeia no backend", () => {
    const request = new Request("http://localhost/sgi/api/accounts/confirmation/confirm", {
      headers: {
        "X-Forwarded-For": "203.0.113.10, 10.0.0.2",
        "X-Real-IP": "198.51.100.99",
      },
    });

    expect(trustedProxyChainHeaders(request)).toEqual({
      "X-Forwarded-For": "203.0.113.10, 10.0.0.2",
    });
  });

  it("não cria origem quando não há cabeçalho", () => {
    expect(trustedProxyChainHeaders(new Request("http://localhost"))).toEqual({});
  });
});
