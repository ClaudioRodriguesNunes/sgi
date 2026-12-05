import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";

const baseURL = process.env.SGI_FRONTEND_URL ?? "http://127.0.0.1:3000";
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext();
const paths = ["/login", "/aluno"];
let failed = false;

try {
  for (const path of paths) {
    const page = await context.newPage();
    await page.goto(`${baseURL}${path}`, { waitUntil: "networkidle" });
    const results = await new AxeBuilder({ page }).analyze();
    console.log(JSON.stringify({ path, final_url: page.url(), violations: results.violations }, null, 2));
    if (results.violations.length > 0) failed = true;
    await page.close();
  }
} finally {
  await context.close();
  await browser.close();
}

process.exitCode = failed ? 1 : 0;
