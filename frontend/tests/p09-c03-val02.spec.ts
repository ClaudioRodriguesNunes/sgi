import { expect, test, type Browser, type Locator, type Page } from "@playwright/test";

type Scenario = {
  course_id: string;
  target_grade_id: string;
  active_activity_id: string;
  active_version_id: string;
};
type Runtime = { run_id: string; scenarios: Record<string, Scenario> };

function env(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`BLOQUEADO_AMBIENTE: ${name} ausente`);
  return value;
}

function runtime(): Runtime {
  return JSON.parse(env("SGI_E2E_FIXTURE_JSON")) as Runtime;
}

function credentials(runId: string): { email: string; password: string } {
  return {
    email: `e2e-p0-${runId}-val02-validator-a@example.invalid`,
    password: `E2E-${runId}-val02-validator-a-2026!`,
  };
}

function panel(page: Page) {
  return page.locator("section[aria-labelledby='activity-version-title']");
}

async function login(page: Page, runId: string) {
  const account = credentials(runId);
  await page.goto("/sgi/login");
  await page.getByLabel("E-mail da conta SGI", { exact: true }).fill(account.email);
  await page.getByLabel("Senha própria do SGI", { exact: true }).fill(account.password);
  await Promise.all([
    page.waitForURL("**/sgi/validador"),
    page.getByRole("button", { name: "Entrar no SGI", exact: true }).click(),
  ]);
}

async function waitPanel(page: Page) {
  const root = panel(page);
  await expect(root).toBeVisible({ timeout: 15000 });
  await expect(root.getByText("Carregando Cursos delegados...", { exact: true })).toHaveCount(0, { timeout: 15000 });
  await expect(root.getByText("Carregando ACs da Grade...", { exact: true })).toHaveCount(0, { timeout: 15000 });
  await expect(root.getByText("Carregando versões...", { exact: true })).toHaveCount(0, { timeout: 15000 });
  return root;
}

async function selectValue(select: Locator, value: string) {
  await expect(select).toBeEnabled({ timeout: 15000 });
  await expect.poll(() => select.locator(`option[value="${value}"]`).count(), { timeout: 15000 }).toBeGreaterThan(0);
  if (await select.inputValue() !== value) await select.selectOption(value);
  await expect(select).toHaveValue(value, { timeout: 15000 });
}

async function settleActivities(root: ReturnType<typeof panel>) {
  await expect(root.getByText("Carregando ACs da Grade...", { exact: true })).toHaveCount(0, { timeout: 15000 });
  await expect(root.getByRole("combobox", { name: "AC", exact: true })).toBeVisible({ timeout: 15000 });
}

async function settleVersions(root: ReturnType<typeof panel>) {
  await expect(root.getByText("Carregando versões...", { exact: true })).toHaveCount(0, { timeout: 15000 });
  await expect(root.getByRole("combobox", { name: "Versão pedagógica", exact: true })).toBeVisible({ timeout: 15000 });
}

async function prepareDraft(page: Page, data: Scenario, label: string): Promise<string> {
  const root = await waitPanel(page);
  await selectValue(root.getByRole("combobox", { name: "Curso delegado", exact: true }), data.course_id);
  await selectValue(root.getByRole("combobox", { name: "Grade", exact: true }), data.target_grade_id);
  await settleActivities(root);
  await selectValue(root.getByRole("combobox", { name: "AC", exact: true }), data.active_activity_id);
  await settleVersions(root);
  await selectValue(root.getByRole("combobox", { name: "Versão pedagógica", exact: true }), data.active_version_id);
  await root.getByRole("button", { name: "Criar nova versão DRAFT", exact: true }).click();
  await root.getByLabel("Nome da Atividade 1", { exact: true }).fill(`Item C03 ${label}`);
  const responsePromise = page.waitForResponse((response) => response.url().includes("/versions") && !response.url().includes("/versions/") && response.request().method() === "POST");
  await root.getByRole("button", { name: "Criar versão DRAFT", exact: true }).click();
  const response = await responsePromise;
  expect(response.status()).toBe(201);
  return String((await response.json()).activity_version_id);
}

async function runVal02(browser: Browser, condition: "N" | "L" | "R", attempt: number) {
  const { run_id: runId, scenarios } = runtime();
  const data = scenarios.val02;
  const first = await browser.newPage();
  const second = await browser.newPage();
  const draftLabel = `${condition}-${attempt}-${Date.now()}`;
  try {
    await login(first, runId);
    const draftVersionId = await prepareDraft(first, data, draftLabel);

    if (condition === "L") {
      await first.route(`**/catalog?*version_id=${draftVersionId}`, async (route) => {
        await new Promise((resolve) => setTimeout(resolve, 750));
        await route.continue();
      });
    }

    await login(second, runId);
    const firstRoot = panel(first);
    const secondRoot = await waitPanel(second);
    await selectValue(firstRoot.getByRole("combobox", { name: "Curso delegado", exact: true }), data.course_id);
    await selectValue(firstRoot.getByRole("combobox", { name: "Grade", exact: true }), data.target_grade_id);
    await settleActivities(firstRoot);
    await selectValue(firstRoot.getByRole("combobox", { name: "AC", exact: true }), data.active_activity_id);
    await settleVersions(firstRoot);
    await selectValue(secondRoot.getByRole("combobox", { name: "Curso delegado", exact: true }), data.course_id);
    await selectValue(secondRoot.getByRole("combobox", { name: "Grade", exact: true }), data.target_grade_id);
    await settleActivities(secondRoot);
    await selectValue(secondRoot.getByRole("combobox", { name: "AC", exact: true }), data.active_activity_id);
    await settleVersions(secondRoot);

    if (condition === "R") {
      await selectValue(firstRoot.getByRole("combobox", { name: "Versão pedagógica", exact: true }), data.active_version_id);
      await first.route(`**/catalog?*version_id=${draftVersionId}`, async (route) => {
        await new Promise((resolve) => setTimeout(resolve, 750));
        await route.continue();
      });
    }

    await Promise.all([
      selectValue(firstRoot.getByRole("combobox", { name: "Versão pedagógica", exact: true }), draftVersionId),
      selectValue(secondRoot.getByRole("combobox", { name: "Versão pedagógica", exact: true }), draftVersionId),
    ]);
    const firstName = `Item C03 ${draftLabel}-first`;
    const secondName = `Item C03 ${draftLabel}-second`;
    await firstRoot.getByLabel("Nome da Atividade 1", { exact: true }).fill(firstName);
    await secondRoot.getByLabel("Nome da Atividade 1", { exact: true }).fill(secondName);
    const firstResponse = first.waitForResponse((response) => response.url().includes(`/versions/${draftVersionId}`) && response.request().method() === "PUT");
    const secondResponse = second.waitForResponse((response) => response.url().includes(`/versions/${draftVersionId}`) && response.request().method() === "PUT");
    await Promise.all([
      firstRoot.getByRole("button", { name: "Salvar DRAFT", exact: true }).click(),
      secondRoot.getByRole("button", { name: "Salvar DRAFT", exact: true }).click(),
    ]);
    const responses = await Promise.all([firstResponse, secondResponse]);
    const observed = await Promise.all(responses.map(async (response) => ({
      status: response.status(),
      body: await response.json().catch(() => null),
      name: String((response.request().postDataJSON() as { items: [{ name: string }] }).items[0].name),
    })));
    expect(observed.map((item) => item.status).sort(), JSON.stringify(observed)).toEqual([200, 412]);
    const persisted = await first.evaluate(async ({ courseId, gradeId, activityId, versionId }) => {
      const response = await fetch(`/sgi/api/academic/catalog/courses/${courseId}/grades/${gradeId}/activities/${activityId}/catalog?version_id=${versionId}`);
      return { status: response.status, body: await response.json() };
    }, { courseId: data.course_id, gradeId: data.target_grade_id, activityId: data.active_activity_id, versionId: draftVersionId });
    expect(persisted.status).toBe(200);
    const winner = observed.find((item) => item.status === 200);
    expect((persisted.body as { items: [{ name: string }] }).items[0].name).toBe(winner?.name);
    await test.info().attach(`val02-${condition}-${attempt}`, {
      body: JSON.stringify({ condition, attempt, draft_version_id: draftVersionId, observed, persisted }, null, 2),
      contentType: "application/json",
    });
  } finally {
    await second.close();
    await first.close();
  }
}

test.describe("P09-C03 Executor · VAL-02 estabilidade autorizada", () => {
  test.describe.configure({ mode: "serial", timeout: 180000 });
  test.beforeEach(() => {
    if (process.env.SGI_E2E_DATABASE_NAME !== "sgi_e2e_local" || process.env.SGI_E2E_TARGET_CONFIRMED !== "1") {
      throw new Error("ALVO_INSEGURO: bateria C03 exige banco autorizado explicitamente confirmado");
    }
  });
  for (const [condition, attempt] of [["N", 1], ["N", 2], ["L", 1], ["L", 2], ["R", 1], ["R", 2]] as const) {
    test(`E2E-VAL-02 C03 condição ${condition} corrida ${attempt}`, async ({ browser }) => {
      await runVal02(browser, condition, attempt);
    });
  }
});
