/// <reference types="vitest/config" />
import { realpathSync } from "node:fs";
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Windows paths are case-insensitive but the toolchain keys modules by path string; a terminal in
// "c:\..." vs Node resolving "C:\..." loaded React twice into one bundle. Use the on-disk spelling.
// (npm scripts also run every tool from the canonical cwd: see scripts/canonical.mjs.)
const projectRoot = realpathSync.native(import.meta.dirname);

// The browser talks to "/api"; Vite forwards it to FastAPI, so the app is same-origin in
// development and preview. Override the backend with SMARTDOCS_API_TARGET.
const apiTarget = process.env.SMARTDOCS_API_TARGET ?? "http://127.0.0.1:8000";
const proxy = {
  "/api": {
    target: apiTarget,
    changeOrigin: true,
    rewrite: (p: string) => p.replace(/^\/api/, ""),
    // Synchronous ingestion can take minutes for large uploads.
    timeout: 15 * 60 * 1000,
    proxyTimeout: 15 * 60 * 1000,
  },
};

export default defineConfig({
  root: projectRoot,
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.join(projectRoot, "src") } },
  server: { port: 5173, strictPort: true, proxy },
  preview: { port: 4173, strictPort: true, proxy },
  build: {
    // The framework chunk (React, router, query, Radix, icons) is ~520 kB raw / ~160 kB gzip and is
    // cached across pages; route code is split per screen.
    chunkSizeWarningLimit: 600,
    rolldownOptions: {
      output: {
        // Stable, cache-friendly vendor chunks: framework code in one chunk, the markdown
        // renderer (only used by Ask) in another, route code split per page.
        codeSplitting: {
          groups: [
            {
              name: "react-vendor",
              test: /node_modules[\\/](react|react-dom|scheduler|react-router|@tanstack|@radix-ui|radix-ui|sonner|lucide-react)[\\/]/,
              priority: 20,
            },
            { name: "markdown", test: /node_modules[\\/](react-markdown|remark-|micromark|mdast-|unified|hast-|unist-|vfile|property-information)/, priority: 10 },
          ],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: [path.join(projectRoot, "src", "test", "setup.ts")],
    include: ["src/**/*.test.{ts,tsx}"],
    css: false,
    // Above Testing Library's 10 s findBy* wait (src/test/setup.ts): cold starts transform and load
    // lazy route chunks, and a test must not time out while a query is still legitimately waiting.
    testTimeout: 20_000,
  },
});
