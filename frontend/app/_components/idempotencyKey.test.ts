import { describe, expect, it, vi } from "vitest";

import { createIdempotencyKey } from "./idempotencyKey";

describe("createIdempotencyKey", () => {
  it("usa randomUUID quando a API está disponível", () => {
    const randomUUID = vi.fn(() => "uuid-nativo");

    expect(createIdempotencyKey({ randomUUID })).toBe("uuid-nativo");
    expect(randomUUID).toHaveBeenCalledOnce();
  });

  it("gera UUID v4 seguro quando randomUUID não está disponível", () => {
    let calls = 0;
    const getRandomValues = <T extends ArrayBufferView>(array: T): T => {
      calls += 1;
      const bytes = new Uint8Array(
        array.buffer,
        array.byteOffset,
        array.byteLength,
      );
      bytes.set([
        0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x06, 0x77,
        0xc8, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff,
      ]);
      return array;
    };

    expect(createIdempotencyKey({ getRandomValues })).toBe(
      "00112233-4455-4677-8899-aabbccddeeff",
    );
    expect(calls).toBe(1);
  });

  it("recusa gerar uma chave fraca sem fonte criptográfica", () => {
    expect(() => createIdempotencyKey({})).toThrow(
      "Este navegador não oferece geração criptográfica segura para anexar arquivos.",
    );
  });
});
