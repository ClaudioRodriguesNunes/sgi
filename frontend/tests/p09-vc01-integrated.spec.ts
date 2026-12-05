import { expect, Page, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const RUN_ID = "p09vc01-20261116-055700";
const ADMIN_EMAIL = `p09vc01-${RUN_ID}-reporting-admin@example.invalid`;
const ADMIN_PASSWORD = "P09VC01-Reporting-Admin-2026!";
const NO_EXPORT_EMAIL = `p09vc01-${RUN_ID}-student-no-export@id.uff.br`;
const NO_EXPORT_PASSWORD = "P09VC01-Student-NoExport-2026!";
const EXPORT_EMAIL = `p09vc01-${RUN_ID}-student-grant-export-v2@id.uff.br`;
const EXPORT_PASSWORD = "P09VC01-Student-LegacyGrant-2026!";
const EVIDENCE_ROOT = process.env.P09_FRONTEND_EVIDENCE_DIR ?? path.resolve("..", "P09-VC01-EVIDENCIAS-TESTE");

async function login(page: Page, email: string, password: string, route: string) {
  await page.goto("/sgi/login");
  await page.getByLabel("E-mail da conta SGI", { exact: true }).fill(email);
  await page.getByLabel("Senha própria do SGI", { exact: true }).fill(password);
  await Promise.all([
    page.waitForURL((url) => url.pathname === `/sgi/${route}`),
    page.getByRole("button", { name: "Entrar no SGI", exact: true }).click(),
  ]);
}

async function jsonFetch(page: Page, url: string, init?: RequestInit) {
  return page.evaluate(async ({ url, init }) => {
    const response = await fetch(url, { ...init, headers: { "content-type": "application/json", ...(init?.headers ?? {}) } });
    const text = await response.text();
    let body: unknown = null;
    try { body = JSON.parse(text); } catch { body = text; }
    return { status: response.status, body };
  }, { url, init });
}

test.describe("P09-VC01 integrated frontend/backend", () => {
  test.describe.configure({ timeout: 90_000 });

  test("P05-R01/P07-R01 · admin read-only detail through same-origin BFF", async ({ page }) => {
    const evidencePath = path.join(EVIDENCE_ROOT, "p09vc01-20261116-055700", "B02-integracao", "P05-R01-P07-R01-integrated-admin-readonly.json");
    const evidence = JSON.parse(fs.readFileSync(evidencePath, "utf8")) as { certificate_id: string };
    await login(page, ADMIN_EMAIL, ADMIN_PASSWORD, "admin");
    await expect(page.getByRole("heading", { name: "Perfis privilegiados e escopo de cursos", exact: true })).toBeVisible();
    const detail = await jsonFetch(page, `/sgi/api/academic/validator-certificates/${encodeURIComponent(evidence.certificate_id)}`);
    const file = await jsonFetch(page, `/sgi/api/academic/validator-certificates/${encodeURIComponent(evidence.certificate_id)}/file`);
    const decision = await jsonFetch(page, `/sgi/api/academic/validator-certificates/${encodeURIComponent(evidence.certificate_id)}/decision`, { method: "POST", body: JSON.stringify({ decision: "VALIDADO", justification: "Tentativa negativa via BFF." }) });
    const institutional = await jsonFetch(page, `/sgi/api/academic/validator-certificates/${encodeURIComponent(evidence.certificate_id)}/institutional`);
    expect(detail.status).toBe(200);
    expect((detail.body as Record<string, unknown>).institutional_status).toBe("ENCAMINHADO_PARA_TRAMITACAO");
    expect(file.status).toBe(403);
    expect(decision.status).toBe(403);
    expect(institutional.status).toBe(403);
    expect(JSON.stringify(detail.body).toLowerCase()).not.toMatch(/storage_path|storage_reference|token|https?:\/\//);
    await test.info().attach("P05-P07-frontend-controls.json", { body: JSON.stringify({ detail_status: detail.status, file_status: file.status, decision_status: decision.status, institutional_status: institutional.status }), contentType: "application/json" });
  });

  test("P07-R02 · student UI preserves reports and denies EXPORT_DATA", async ({ page }) => {
    await login(page, NO_EXPORT_EMAIL, NO_EXPORT_PASSWORD, "aluno");
    await expect(page.getByRole("heading", { name: "Progresso curricular", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Consultas paginadas do SGI", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Exportar CSV", exact: true })).toHaveCount(0);
    const noCaps = await jsonFetch(page, "/sgi/api/academic/reports/capabilities");
    const noExport = await jsonFetch(page, "/sgi/api/academic/reports/exports", { method: "POST", headers: { "idempotency-key": `p09vc01-ui-denied-${Date.now()}` }, body: JSON.stringify({ report_type: "STUDENT_HOURS_SCOPED", filters: { student_id: "self", course_id: "self" } }) });
    expect(noCaps.status).toBe(200);
    expect((noCaps.body as Record<string, unknown>).can_export).toBe(false);
    expect(noExport.status).toBe(403);

    await page.context().clearCookies();
    await login(page, EXPORT_EMAIL, EXPORT_PASSWORD, "aluno");
    await expect(page.getByRole("button", { name: "Exportar CSV", exact: true })).toHaveCount(0);
    const secondCaps = await jsonFetch(page, "/sgi/api/academic/reports/capabilities");
    const secondExport = await jsonFetch(page, "/sgi/api/academic/reports/exports", { method: "POST", headers: { "idempotency-key": `p09vc01-ui-denied-second-${Date.now()}` }, body: JSON.stringify({ report_type: "STUDENT_HOURS_SCOPED", filters: { student_id: "self", course_id: "self" } }) });
    expect(secondCaps.status).toBe(200);
    expect((secondCaps.body as Record<string, unknown>).can_export).toBe(false);
    expect(secondExport.status).toBe(403);
    await test.info().attach("P07-R02-frontend-controls.json", { body: JSON.stringify({ first_student: { capabilities: noCaps, direct_export: noExport }, second_student: { capabilities: secondCaps, direct_export: secondExport } }), contentType: "application/json" });
  });
});
