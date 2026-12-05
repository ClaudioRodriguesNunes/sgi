import { describe, expect, it } from "vitest";

import { withSgiBasePath } from "./sgiPath";

describe("withSgiBasePath", () => {
  it("prefixa rotas internas sem prefixo e não duplica /sgi", () => {
    expect(withSgiBasePath("/api/academic/reports/jobs/task-1/result")).toBe("/sgi/api/academic/reports/jobs/task-1/result");
    expect(withSgiBasePath("/sgi/api/academic/reports/jobs/task-1/result")).toBe("/sgi/api/academic/reports/jobs/task-1/result");
  });

  it("preserva URLs externas e valores relativos", () => {
    expect(withSgiBasePath("https://example.invalid/report.csv")).toBe("https://example.invalid/report.csv");
    expect(withSgiBasePath("//example.invalid/report.csv")).toBe("//example.invalid/report.csv");
    expect(withSgiBasePath("report.csv")).toBe("report.csv");
  });

  it("preserva query strings e fragmentos sem duplicar /sgi", () => {
    expect(withSgiBasePath("/aluno?tab=historico#student-certificate-history")).toBe(
      "/sgi/aluno?tab=historico#student-certificate-history",
    );
    expect(withSgiBasePath("/sgi?tab=historico#student-certificate-history")).toBe(
      "/sgi?tab=historico#student-certificate-history",
    );
    expect(withSgiBasePath("/sgi/aluno#student-certificate-history")).toBe(
      "/sgi/aluno#student-certificate-history",
    );
  });
});
