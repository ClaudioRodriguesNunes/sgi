import { expect, Locator, Page, test } from "@playwright/test";

type Scenario = {
  course_id: string;
  origin_grade_id: string;
  target_grade_id: string;
  draft_activity_id: string;
  active_activity_id: string;
  draft_version_id: string;
  active_version_id: string;
  delegation_id: string;
  binding_a_id: string;
  binding_b_id: string;
  binding_c_id: string;
  migration_id: string;
  submission_val03_id: string | null;
  submission_alu04_id: string | null;
  account_ids: Record<string, string>;
  account_emails: Record<string, string>;
};
type Runtime = { run_id: string; scenarios: Record<string, Scenario> };

const SGI_BASE_PATH = "/sgi";

function sgiPagePath(path: string): string {
  return path === SGI_BASE_PATH || path.startsWith(`${SGI_BASE_PATH}/`)
    ? path
    : `${SGI_BASE_PATH}${path}`;
}

function env(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`BLOQUEADO_AMBIENTE: ${name} ausente`);
  return value;
}

function runtime(): Runtime {
  const value = JSON.parse(env("SGI_E2E_FIXTURE_JSON")) as Runtime;
  if (!value.run_id || !value.scenarios) throw new Error("FIXTURE_MANIFESTO_INVALIDO: execução sem namespaces");
  return value;
}

function scenario(name: string): Scenario {
  const value = runtime().scenarios[name];
  if (!value) throw new Error(`FIXTURE_MANIFESTO_INVALIDO: cenário ${name} ausente`);
  return value;
}

function credentials(name: string, role: string): { email: string; password: string } {
  const runId = runtime().run_id;
  const roleSlug = role.replaceAll("_", "-");
  // ALUNO accounts are provisioned through the real institutional identity
  // contract; privileged synthetic accounts may keep the generic test domain.
  const emailDomain = role.startsWith("student") ? "id.uff.br" : "example.invalid";
  return {
    email: `e2e-p0-${runId}-${name}-${roleSlug}@${emailDomain}`,
    password: `E2E-${runId}-${name}-${roleSlug}-2026!`,
  };
}

function assertSafeSyntheticTarget(): void {
  const database = env("SGI_E2E_DATABASE_NAME");
  if (database !== "sgi_e2e_local" || process.env.SGI_E2E_TARGET_CONFIRMED !== "1") {
    throw new Error("ALVO_INSEGURO: bateria P0 exige banco autorizado explicitamente confirmado");
  }
}

async function login(page: Page, scenarioName: string, role: string, path: string) {
  const account = credentials(scenarioName, role);
  await page.goto(sgiPagePath("/login"));
  await page.getByLabel("E-mail da conta SGI", { exact: true }).fill(account.email);
  await page.getByLabel("Senha própria do SGI", { exact: true }).fill(account.password);
  await Promise.all([
    page.waitForURL((url) => ["/admin", "/aluno", "/validador"].some((route) => url.pathname === sgiPagePath(route))),
    page.getByRole("button", { name: "Entrar no SGI", exact: true }).click(),
  ]);
  if (new URL(page.url()).pathname !== sgiPagePath(path)) {
    await page.goto(sgiPagePath(path));
    await page.waitForURL((url) => url.pathname === sgiPagePath(path));
  }
}

function exactField(container: Locator, label: string) {
  return container.getByRole("combobox", { name: label, exact: true });
}

async function selectFixtureOption(select: Locator, value: string) {
  await expect(select).toBeVisible({ timeout: 15000 });
  await expect(select).toBeEnabled({ timeout: 15000 });
  await expect.poll(
    () => select.locator(`option[value="${value}"]`).count(),
    { timeout: 15000, message: `opção de fixture ausente: ${value}` },
  ).toBeGreaterThan(0);
  // These controls auto-select their first valid value. Re-dispatching a
  // change for that same value clears dependent state in the UI without
  // changing the state key that reloads it (notably the AC selector).
  if (await select.inputValue() !== value) await select.selectOption(value);
  await expect(select).toHaveValue(value, { timeout: 15000 });
}

async function waitForTextToDisappear(container: Locator | Page, text: string) {
  await expect(container.getByText(text, { exact: true })).toHaveCount(0, { timeout: 15000 });
}

async function waitForCatalogPanel(panel: Locator) {
  await expect(panel).toBeVisible({ timeout: 15000 });
  await waitForTextToDisappear(panel, "Carregando Cursos delegados...");
  await expect(panel.getByRole("combobox", { name: "Curso delegado", exact: true })).toBeVisible({ timeout: 15000 });
  await waitForTextToDisappear(panel, "Carregando ACs da Grade...");
  await waitForTextToDisappear(panel, "Carregando versões...");
}

async function waitForDecisionWorkspace(page: Page) {
  await waitForTextToDisappear(page, "Carregando pendências de vínculo...");
  await waitForTextToDisappear(page, "Carregando Submissões...");
}

async function attachJson(name: string, value: unknown) {
  await test.info().attach(name, { body: JSON.stringify(value, null, 2), contentType: "application/json" });
}

async function capturePage(name: string, page: Page) {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
  await attachJson(`${name}-location`, { url: page.url() });
}

async function bffJson(page: Page, path: string, init?: RequestInit) {
  return page.evaluate(async ({ path, init }) => {
    const response = await fetch(path, { ...init, headers: { "content-type": "application/json", ...(init?.headers ?? {}) } });
    const body = await response.json().catch(() => null);
    return { status: response.status, body };
  }, { path, init });
}

test.describe("MC-SGI-AC-002 · oito fluxos P0 VFI independentes", () => {
  // These browser workflows create independent contexts and wait for durable
  // state transitions. The default 30s is insufficient on a local Windows
  // development stack, while each assertion remains bounded.
  test.describe.configure({ timeout: 90_000 });
  test.beforeEach(() => assertSafeSyntheticTarget());

  test("E2E-ADM-01 · administração estrutural e separação de permissões", async ({ page }) => {
    const data = scenario("adm01");
    await login(page, "adm01", "admin", "/admin");
    await expect(page.getByRole("heading", { name: "Perfis privilegiados e escopo de cursos", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Cursos, Grades e ACs", exact: true })).toBeVisible();
    const catalog = page.locator("section[aria-labelledby='catalog-admin-title']");
    await expect(catalog).toBeVisible({ timeout: 15000 });
    await waitForTextToDisappear(catalog, "Carregando catálogo...");
    const courseSelect = catalog.getByRole("combobox", { name: "Curso selecionado", exact: true });
    const gradeSelect = catalog.getByRole("combobox", { name: "Grade selecionada", exact: true });
    await expect(courseSelect).toBeVisible({ timeout: 15000 });
    // AcademicCatalogAdmin can have duplicate initial course loads in the
    // dev/test runtime. Let all of them settle before selecting the fixture
    // course, otherwise a late default can restore the institutional course.
    await page.waitForLoadState("networkidle", { timeout: 15000 });
    await selectFixtureOption(courseSelect, data.course_id);
    await selectFixtureOption(gradeSelect, data.target_grade_id);
    await expect(gradeSelect.locator(`option[value="${data.target_grade_id}"]`)).toBeAttached();
    await expect(gradeSelect).toContainText("Grade E2E P0 origem");
    await expect(gradeSelect).toContainText("Grade E2E P0 destino");
    await waitForTextToDisappear(page, "Carregando ACs...");
    const grades = await bffJson(page, `/sgi/api/academic/admin/courses/${encodeURIComponent(data.course_id)}/grades`);
    const activities = await bffJson(page, `/sgi/api/academic/catalog/courses/${encodeURIComponent(data.course_id)}/grades/${encodeURIComponent(data.target_grade_id)}/activities`);
    expect(grades.status).toBe(200);
    expect(activities.status).toBe(200);
    expect((grades.body as Array<Record<string, unknown>>).map((item) => item.grade_id)).toEqual(expect.arrayContaining([data.origin_grade_id, data.target_grade_id]));
    expect((activities.body as Array<Record<string, unknown>>).length).toBeGreaterThan(0);
    await attachJson("persistence-contract", { course_id: data.course_id, grade_ids: [data.origin_grade_id, data.target_grade_id], grades, activities });
    await capturePage("E2E-ADM-01", page);
  });

  test("E2E-VAL-01 · criação e publicação das regras com seletores inequívocos", async ({ page }) => {
    const data = scenario("val01");
    await login(page, "val01", "validator_a", "/validador");
    const panel = page.locator("section[aria-labelledby='activity-version-title']");
    await expect(panel.getByRole("heading", { name: "Aprovação, Atividades e Regras", exact: true })).toBeVisible();
    await waitForCatalogPanel(panel);
    const course = exactField(panel, "Curso delegado");
    const grade = exactField(panel, "Grade");
    const activity = exactField(panel, "AC");
    await selectFixtureOption(course, data.course_id);
    await selectFixtureOption(grade, data.target_grade_id);
    await selectFixtureOption(activity, data.active_activity_id);
    await expect(panel.getByText("AC ACTIVE: configuração pedagógica autorizada", { exact: false })).toBeVisible();
    const version = exactField(panel, "Versão pedagógica");
    await expect(version).toContainText("ACTIVE");
    await selectFixtureOption(version, data.active_version_id);
    await expect(panel.getByText("Regras globais", { exact: true })).toBeVisible();
    await expect(panel.getByLabel("Detalhes da versão publicada", { exact: true })).toBeVisible();
    await panel.getByRole("button", { name: "Criar nova versão DRAFT", exact: true }).click();
    await panel.getByLabel("Início da vigência (mês/ano)", { exact: true }).fill("2025-01");
    await panel.getByLabel("Nome da Atividade 1", { exact: true }).fill("Atividade VAL-01 persistida");
    await panel.getByRole("button", { name: "Adicionar Regra à Atividade", exact: true }).click();
    const activityRule = panel.locator('[aria-label="Regras da Atividade 1"]');
    await activityRule.getByRole("combobox").selectOption("MAX_HOURS");
    await activityRule.getByRole("spinbutton").fill("20");
    const globalRules = panel.getByRole("group", { name: "Regras Globais", exact: true });
    await globalRules.getByRole("button", { name: "Adicionar Regra Global", exact: true }).click();
    await globalRules.getByRole("combobox").selectOption("TOTAL_HOURS");
    await globalRules.getByRole("spinbutton").fill("40");
    const createResponse = page.waitForResponse((response) => response.url().includes(`/versions`) && !response.url().includes(`/versions/`) && response.request().method() === "POST");
    await panel.getByRole("button", { name: "Criar versão DRAFT", exact: true }).click();
    const createdResponse = await createResponse;
    const createdBody = await createdResponse.json();
    expect(createdResponse.status()).toBe(201);
    expect(createdBody).toMatchObject({ status: "DRAFT", activity_id: data.active_activity_id });
    const createdVersionId = String(createdBody.activity_version_id);
    await expect(page.getByText("Versão DRAFT salva. O conteúdo ainda não está publicado.", { exact: true })).toBeVisible({ timeout: 15000 });
    const publishResponse = page.waitForResponse((response) => response.url().includes(`/versions/${createdVersionId}/publish`) && response.request().method() === "POST");
    await panel.getByRole("button", { name: "Publicar versão ACTIVE", exact: true }).click();
    const publishedResponse = await publishResponse;
    const publishedBody = await publishedResponse.json();
    expect(publishedResponse.status()).toBe(200);
    expect(publishedBody).toMatchObject({ activity_version_id: createdVersionId, status: "ACTIVE" });
    const reread = await bffJson(page, `/sgi/api/academic/catalog/courses/${encodeURIComponent(data.course_id)}/grades/${encodeURIComponent(data.target_grade_id)}/activities/${encodeURIComponent(data.active_activity_id)}/versions`);
    const persistedCatalog = await bffJson(page, `/sgi/api/academic/catalog/courses/${encodeURIComponent(data.course_id)}/grades/${encodeURIComponent(data.target_grade_id)}/activities/${encodeURIComponent(data.active_activity_id)}/catalog?version_id=${encodeURIComponent(createdVersionId)}`);
    expect(reread.status).toBe(200);
    expect(persistedCatalog.status).toBe(200);
    expect((reread.body as Array<Record<string, unknown>>).find((item) => item.activity_version_id === createdVersionId)).toMatchObject({ status: "ACTIVE" });
    expect(persistedCatalog.body).toMatchObject({ items: [expect.objectContaining({ name: "Atividade VAL-01 persistida" })], global_rules: [expect.objectContaining({ rule_kind: "TOTAL_HOURS" })] });
    await attachJson("persistence-contract", { course_id: data.course_id, activity_id: data.active_activity_id, initial_version_id: data.active_version_id, created_version_id: createdVersionId, create_status: createdResponse.status(), publish_status: publishedResponse.status(), reread, persistedCatalog });
    await capturePage("E2E-VAL-01", page);
  });

  test("E2E-VAL-02 · concorrência rejeita a segunda atualização da mesma DRAFT", async ({ browser }) => {
    const data = scenario("val02");
    const first = await browser.newContext();
    const second = await browser.newContext();
    const firstPage = await first.newPage();
    const secondPage = await second.newPage();
    try {
      await Promise.all([login(firstPage, "val02", "validator_a", "/validador"), login(secondPage, "val02", "validator_a", "/validador")]);
      const pages = [firstPage, secondPage];
      for (const testPage of pages) {
        const panel = testPage.locator("section[aria-labelledby='activity-version-title']");
        await waitForCatalogPanel(panel);
        const course = exactField(panel, "Curso delegado");
        const grade = exactField(panel, "Grade");
        const activity = exactField(panel, "AC");
        await selectFixtureOption(course, data.course_id);
        await selectFixtureOption(grade, data.target_grade_id);
        await selectFixtureOption(activity, data.draft_activity_id);
        await waitForTextToDisappear(panel, "Carregando versões...");
        await selectFixtureOption(exactField(panel, "Versão pedagógica"), data.draft_version_id);
        await expect(panel.getByRole("button", { name: "Salvar DRAFT", exact: true })).toBeVisible();
        await panel.getByLabel("Nome da Atividade 1", { exact: true }).fill("Item DRAFT E2E P0 concorrente");
        await panel.getByRole("button", { name: "Remover regra", exact: true }).click();
      }
      const response1 = firstPage.waitForResponse((response) => response.url().includes(`/versions/${data.draft_version_id}`) && response.request().method() === "PUT");
      const response2 = secondPage.waitForResponse((response) => response.url().includes(`/versions/${data.draft_version_id}`) && response.request().method() === "PUT");
      await Promise.all([firstPage.getByRole("button", { name: "Salvar DRAFT", exact: true }).click(), secondPage.getByRole("button", { name: "Salvar DRAFT", exact: true }).click()]);
      const responses = await Promise.all([response1, response2]);
      const statuses = responses.map((response) => response.status());
      expect(statuses).toEqual(expect.arrayContaining([200, 412]));
      const persisted = await bffJson(firstPage, `/sgi/api/academic/catalog/courses/${encodeURIComponent(data.course_id)}/grades/${encodeURIComponent(data.target_grade_id)}/activities/${encodeURIComponent(data.draft_activity_id)}/catalog?version_id=${encodeURIComponent(data.draft_version_id)}`);
      expect(persisted.status).toBe(200);
      expect(persisted.body).toMatchObject({ items: [expect.objectContaining({ name: "Item DRAFT E2E P0 concorrente" })] });
      await attachJson("persistence-contract", { activity_version_id: data.draft_version_id, response_statuses: statuses, persisted });
      await capturePage("E2E-VAL-02-first", firstPage);
      await capturePage("E2E-VAL-02-second", secondPage);
    } finally {
      await second.close();
      await first.close();
    }
  });

  test("E2E-ALU-01 · confirmação do vínculo acadêmico", async ({ browser }) => {
    const data = scenario("alu01");
    const validator = await browser.newContext();
    const student = await browser.newContext();
    const validatorPage = await validator.newPage();
    const studentPage = await student.newPage();
    try {
      await login(validatorPage, "alu01", "validator_a", "/validador/decisoes-academicas");
      await waitForDecisionWorkspace(validatorPage);
      const bindingEnrollment = `E2E-${runtime().run_id}-alu01-A-RAW`;
      const card = validatorPage.locator("li.academic-decision-card").filter({ hasText: bindingEnrollment });
      await expect(card).toBeVisible({ timeout: 15000 });
      await selectFixtureOption(card.getByRole("combobox", { name: "Curso autorizado", exact: true }), data.course_id);
      await selectFixtureOption(card.getByRole("combobox", { name: "Grade inicial e atual", exact: true }), data.origin_grade_id);
      await expect(card.getByRole("button", { name: "Confirmar vínculo", exact: true })).toBeEnabled();
      await card.getByRole("button", { name: "Confirmar vínculo", exact: true }).click();
      await expect(card).toContainText("Decisão final imutável", { timeout: 15000 });
      await login(studentPage, "alu01", "student_a", "/aluno");
      await waitForTextToDisappear(studentPage, "Carregando vínculo acadêmico...");
      await expect(studentPage.getByRole("heading", { name: "Vínculo confirmado", exact: true })).toBeVisible();
      const binding = await bffJson(studentPage, "/sgi/api/academic/binding");
      expect(binding.status).toBe(200);
      expect(binding.body).toMatchObject({ status: "CONFIRMED", course_id: data.course_id, current_grade_id: data.origin_grade_id });
      await attachJson("persistence-contract", binding);
      await capturePage("E2E-ALU-01-validator", validatorPage);
      await capturePage("E2E-ALU-01-student", studentPage);
    } finally {
      await student.close();
      await validator.close();
    }
  });

  test("E2E-ALU-02 · solicitação e aprovação de migração", async ({ browser }) => {
    const data = scenario("alu02");
    const validator = await browser.newContext();
    const student = await browser.newContext();
    const validatorPage = await validator.newPage();
    const studentPage = await student.newPage();
    try {
      await login(validatorPage, "alu02", "validator_a", "/validador/decisoes-academicas");
      await waitForDecisionWorkspace(validatorPage);
      const panel = validatorPage.locator("section[aria-labelledby='validator-migration-title']");
      await panel.getByRole("button", { name: `Abrir ${data.migration_id}`, exact: true }).click();
      await panel.getByLabel("Justificativa da decisão", { exact: true }).fill("Aprovação sintética da sucessão autorizada.");
      await panel.getByRole("button", { name: "Aprovar migração", exact: true }).click();
      await expect(panel).toContainText("Aprovada");
      await login(studentPage, "alu02", "student_b", "/aluno");
      await expect(studentPage.getByRole("heading", { name: "Aprovada", exact: true })).toBeVisible();
      await expect(studentPage.getByRole("article", { name: "Estado do vínculo acadêmico" }).getByText("Grade E2E P0 destino", { exact: true })).toBeVisible();
      await attachJson("persistence-contract", await bffJson(studentPage, "/sgi/api/academic/binding"));
      await capturePage("E2E-ALU-02-validator", validatorPage);
      await capturePage("E2E-ALU-02-student", studentPage);
    } finally {
      await student.close();
      await validator.close();
    }
  });

  test("E2E-ALU-03 · criação, upload PDF, envio, persistência e reload", async ({ page }) => {
    const data = scenario("alu03");
    await login(page, "alu03", "student_c", "/aluno");
    await expect(page.getByRole("heading", { name: "Submissão acadêmica", exact: true })).toBeVisible();
    await waitForTextToDisappear(page, "Carregando ACs aplicáveis e Submissões...");
    await selectFixtureOption(page.getByLabel("AC / Atividade", { exact: true }), data.active_activity_id);
    await page.getByLabel("Carga horária declarada", { exact: true }).fill("10");
    await page.getByLabel("Mês de realização", { exact: true }).fill("10");
    await page.getByLabel("Ano de realização", { exact: true }).fill("2026");
    await page.getByLabel("Semestre de referência", { exact: true }).fill("2026.2");
    await page.getByLabel("Instituição ou projeto responsável", { exact: true }).fill("Instituição sintética E2E P0");
    await page.getByLabel("Tipo do comprovante", { exact: true }).fill("Comprovante sintético");
    await page.locator("#submission-observations").fill("Fluxo de navegador sem dado pessoal.");
    await page.locator("#submission-evidence").setInputFiles({ name: "comprovante-e2e-p0-ui.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n") });
    await page.getByRole("button", { name: "Criar e enviar Submissão", exact: true }).click();
    await expect(page.getByText("Submissão enviada para análise.", { exact: true })).toBeVisible();
    const submissions = await bffJson(page, "/sgi/api/academic/submissions");
    expect(submissions.status).toBe(200);
    const created = (submissions.body as Array<Record<string, unknown>>).find((item) => item.activity_id === data.active_activity_id && item.status === "SUBMITTED");
    if (!created) throw new Error("ALU-03: submissão SUBMITTED criada pela UI não foi encontrada");
    expect(created).toMatchObject({ course_id: data.course_id, grade_id: data.target_grade_id, activity_version_id: data.active_version_id });
    const submissionId = String(created.submission_id);
    const evidenceBeforeReload = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(submissionId)}/evidence`);
    expect(evidenceBeforeReload.status).toBe(200);
    expect(evidenceBeforeReload.body).toMatchObject([expect.objectContaining({ mime_type: "application/pdf" })]);
    await page.reload();
    await waitForTextToDisappear(page, "Carregando ACs aplicáveis e Submissões...");
    const reloadedSubmissions = await bffJson(page, "/sgi/api/academic/submissions");
    expect(reloadedSubmissions.status).toBe(200);
    const submissionIndex = (reloadedSubmissions.body as Array<Record<string, unknown>>).findIndex((item) => item.submission_id === submissionId);
    expect(submissionIndex).toBeGreaterThanOrEqual(0);
    // The student-facing history deliberately does not render opaque IDs. Its
    // list order is the API order, so resolve the persisted record first and
    // scope the UI action to its corresponding history item.
    const createdSubmission = page.getByLabel("Submissões anteriores", { exact: true }).locator("li.certificate-history-item").nth(submissionIndex);
    await expect(createdSubmission).toBeVisible({ timeout: 15000 });
    await createdSubmission.getByRole("button", { name: "Consultar histórico e snapshots", exact: true }).click();
    await expect(page.getByText("Comprovantes:", { exact: false })).toBeVisible({ timeout: 15000 });
    const evidenceAfterReload = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(submissionId)}/evidence`);
    expect(evidenceAfterReload.status).toBe(200);
    expect(evidenceAfterReload.body).toMatchObject([expect.objectContaining({ mime_type: "application/pdf" })]);
    await attachJson("persistence-contract", { submissions: submissions.body, created_submission_id: submissionId, evidence_before_reload: evidenceBeforeReload, evidence_after_reload: evidenceAfterReload });
    await capturePage("E2E-ALU-03", page);
  });

  test("E2E-VAL-03 · análise, complemento, decisão e histórico da submissão elegível", async ({ browser }) => {
    const data = scenario("val03");
    if (!data.submission_val03_id) throw new Error("FIXTURE_MANIFESTO_INVALIDO: VAL-03 sem submissão exata");
    const validator = await browser.newContext();
    const student = await browser.newContext();
    const validatorPage = await validator.newPage();
    const studentPage = await student.newPage();
    const panel = () => validatorPage.locator("section[aria-labelledby='validator-submission-title']");
    try {
      await login(validatorPage, "val03", "validator_a", "/validador/decisoes-academicas");
      await waitForDecisionWorkspace(validatorPage);
      await panel().getByRole("button", { name: `Abrir ${data.submission_val03_id}`, exact: true }).click();
      await expect(panel().getByRole("heading", { name: "Detalhe da Submissão", exact: true })).toBeVisible({ timeout: 15000 });
      const startReview = panel().getByRole("button", { name: "Iniciar análise", exact: true });
      await expect(startReview).toBeVisible({ timeout: 15000 });
      await startReview.click();
      await panel().getByRole("checkbox", { name: "Corrigir instituição ou projeto responsável", exact: true }).check();
      await panel().getByLabel("Orientação para o aluno", { exact: true }).fill("Complemento sintético necessário.");
      await panel().getByRole("button", { name: "Solicitar complementação", exact: true }).click();
      await login(studentPage, "val03", "student_c", "/aluno");
      await expect(studentPage.getByRole("heading", { name: "Submissão acadêmica", exact: true })).toBeVisible();
      await waitForTextToDisappear(studentPage, "Carregando ACs aplicáveis e Submissões...");
      const activitySelect = studentPage.getByRole("combobox", { name: "AC / Atividade", exact: true });
      if (await activitySelect.count()) await selectFixtureOption(activitySelect, data.active_activity_id);
      await studentPage.getByLabel("Instituição ou projeto responsável", { exact: true }).fill("Instituição sintética E2E P0");
      const complementButton = studentPage.getByRole("button", { name: "Enviar complemento", exact: true });
      await expect(complementButton).toBeEnabled({ timeout: 15000 });
      await complementButton.click();
      await expect(studentPage.getByText("Complemento enviado na mesma Submissão para nova análise.", { exact: true })).toBeVisible({ timeout: 15000 });
      await validatorPage.reload();
      await waitForDecisionWorkspace(validatorPage);
      await panel().getByRole("button", { name: `Abrir ${data.submission_val03_id}`, exact: true }).click();
      await expect(panel().getByRole("heading", { name: "Detalhe da Submissão", exact: true })).toBeVisible({ timeout: 15000 });
      await expect(panel().getByRole("button", { name: "Iniciar análise", exact: true })).toHaveCount(0);
      await expect(panel().getByText(/Em análise · state_version/, { exact: false })).toBeVisible({ timeout: 15000 });
      const finalOutcome = panel().getByRole("combobox", { name: "Resultado final", exact: true });
      await expect(finalOutcome).toBeVisible({ timeout: 15000 });
      await finalOutcome.selectOption("APPROVED");
      await panel().getByLabel("Horas reconhecidas", { exact: true }).fill("10");
      await panel().getByLabel("Justificativa da decisão", { exact: true }).fill("Decisão sintética registrada.");
      await panel().getByRole("button", { name: "Registrar decisão final", exact: true }).click();
      await expect(panel()).toContainText("Decisão final imutável", { timeout: 15000 });
      const finalDetail = await bffJson(studentPage, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_val03_id)}`);
      const timeline = await bffJson(studentPage, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_val03_id)}/timeline`);
      const snapshots = await bffJson(studentPage, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_val03_id)}/snapshots`);
      expect(finalDetail.status).toBe(200);
      expect(finalDetail.body).toMatchObject({ status: "APPROVED", recognized_hours: 10 });
      expect(timeline.status).toBe(200);
      expect((timeline.body as Array<Record<string, unknown>>).length).toBeGreaterThanOrEqual(6);
      expect(snapshots.status).toBe(200);
      expect(snapshots.body).toEqual(expect.arrayContaining([expect.objectContaining({ outcome: "APPROVED", recognized_hours: 10 })]));
      await attachJson("persistence-contract", { submission_id: data.submission_val03_id, complement_via_student_ui: true, final_detail: finalDetail, timeline, snapshots });
      await capturePage("E2E-VAL-03-validator", validatorPage);
      await capturePage("E2E-VAL-03-student", studentPage);
    } finally {
      await student.close();
      await validator.close();
    }
  });

  test("E2E-ALU-04 · complemento em NEEDS_INFORMATION sem reutilizar retry terminal", async ({ page }) => {
    const data = scenario("alu04");
    if (!data.submission_alu04_id) throw new Error("FIXTURE_MANIFESTO_INVALIDO: ALU-04 sem submissão exata");
    await login(page, "alu04", "student_c", "/aluno");
    const before = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_alu04_id)}/timeline`);
    expect(before.status).toBe(200);
    const requests = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_alu04_id)}/complement-requests`);
    expect(requests.status).toBe(200);
    const pendingRequest = (requests.body as Array<Record<string, unknown>>).find((item) => !item.response_id);
    expect(pendingRequest?.request_id).toEqual(expect.any(String));
    const complement = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_alu04_id)}/complement`, { method: "POST", body: JSON.stringify({ request_id: String(pendingRequest?.request_id), form_data: { institution: "Instituição sintética de histórico." }, observations: null }) });
    expect(complement.status).toBe(200);
    const after = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_alu04_id)}/timeline`);
    expect(after.status).toBe(200);
    expect((after.body as unknown[]).length).toBeGreaterThan((before.body as unknown[]).length);
    const cancel = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_alu04_id)}/cancel`, { method: "POST", body: JSON.stringify({}) });
    expect(cancel.status).toBe(200);
    expect((cancel.body as Record<string, unknown>).status).toBe("CANCELLED");
    const cancelAgain = await bffJson(page, `/sgi/api/academic/submissions/${encodeURIComponent(data.submission_alu04_id)}/cancel`, { method: "POST", body: JSON.stringify({}) });
    expect(cancelAgain.status).toBeGreaterThanOrEqual(400);
    await attachJson("persistence-contract", { submission_id: data.submission_alu04_id, before, complement, after, cancel, cancel_again: cancelAgain });
    await capturePage("E2E-ALU-04", page);
  });
});
