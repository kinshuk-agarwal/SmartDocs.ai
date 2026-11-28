import path from "node:path";
import { defineConfig } from "@playwright/test";

/**
 * End-to-end tests against the real FastAPI backend (isolated storage, real embeddings, real
 * Chroma + SQLite) and the production frontend build served by `vite preview`.
 *
 * Uses the locally installed Microsoft Edge by default (no browser download). Override with
 * PW_CHANNEL=chrome, or PW_CHANNEL= (empty) to use Playwright's bundled Chromium.
 */
const BACKEND_PORT = Number(process.env.E2E_BACKEND_PORT ?? 8765);
const FRONTEND_PORT = 4173;
const root = path.resolve(import.meta.dirname, "..");
const python = process.env.E2E_PYTHON
  ?? path.join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const channel = process.env.PW_CHANNEL ?? "msedge";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 30_000 },
  reporter: [["list"]],
  outputDir: "test-results",
  use: {
    baseURL: `http://127.0.0.1:${FRONTEND_PORT}`,
    channel: channel || undefined,
    viewport: { width: 1440, height: 900 },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: [
    {
      command: `"${python}" e2e/backend.py --storage e2e/.storage --port ${BACKEND_PORT} --fake-llm --worker`,
      url: `http://127.0.0.1:${BACKEND_PORT}/health`,
      timeout: 180_000,
      reuseExistingServer: false,
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      command: `node scripts/canonical.mjs vite build && node scripts/canonical.mjs vite preview --port ${FRONTEND_PORT} --host 127.0.0.1`,
      url: `http://127.0.0.1:${FRONTEND_PORT}`,
      timeout: 180_000,
      reuseExistingServer: false,
      env: { SMARTDOCS_API_TARGET: `http://127.0.0.1:${BACKEND_PORT}` },
    },
  ],
});
