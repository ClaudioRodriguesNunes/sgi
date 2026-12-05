import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const baseURL = process.env.SGI_FRONTEND_URL ?? "http://127.0.0.1:3000";

test.use({ baseURL });

test("página de login não apresenta violações axe", async ({ page }) => {
  await page.goto("/sgi/login", { waitUntil: "networkidle" });
  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations).toEqual([]);
});

test("página do aluno mantém uma rota auditável ou exige autenticação explicitamente", async ({ page }) => {
  await page.goto("/sgi/aluno", { waitUntil: "networkidle" });
  const finalPath = new URL(page.url()).pathname;
  expect(["/sgi/aluno", "/sgi/login"]).toContain(finalPath);

  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations).toEqual([]);
});
