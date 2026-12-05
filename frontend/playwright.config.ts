import { defineConfig, type ReporterDescription } from "@playwright/test";

const configuredBaseURL = process.env.SGI_FRONTEND_URL;
const configuredOutputDir = process.env.SGI_PLAYWRIGHT_OUTPUT_DIR;
const configuredJsonReport = process.env.SGI_PLAYWRIGHT_JSON_REPORT;

const reporter: ReporterDescription[] | "line" = configuredJsonReport
  ? ([["line"], ["json", { outputFile: configuredJsonReport }]] as unknown as ReporterDescription[])
  : "line";

export default defineConfig({
  testDir: "./tests",
  testMatch: "**/*.spec.ts",
  testIgnore: "**/*.spec.mjs",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter,
  outputDir: configuredOutputDir ?? "test-results",
  use: {
    baseURL: configuredBaseURL ?? "http://127.0.0.1:3000",
    channel: "chrome",
    trace: "retain-on-failure",
  },
});
