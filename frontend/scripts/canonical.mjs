// Run a frontend tool from the canonical (true-case) working directory.
//
// Windows paths are case-insensitive, but Vite/Rolldown/Vitest key modules by path string. When a
// terminal starts in "c:\..." while Node resolves packages as "C:\...", the same package can load
// twice (two Reacts in a bundle, two Vitest instances in tests). realpathSync.native returns the
// on-disk spelling, so every tool sees one consistent path.
//
//   node scripts/canonical.mjs <vite|vitest|tsc|playwright> [...args]
import { spawnSync } from "node:child_process";
import { realpathSync } from "node:fs";
import path from "node:path";

const ENTRIES = {
  vite: "vite/bin/vite.js",
  vitest: "vitest/vitest.mjs",
  tsc: "typescript/bin/tsc",
  playwright: "@playwright/test/cli.js",
};

const [tool, ...args] = process.argv.slice(2);
if (!ENTRIES[tool]) {
  console.error(`usage: node scripts/canonical.mjs <${Object.keys(ENTRIES).join("|")}> [...args]`);
  process.exit(2);
}
const cwd = realpathSync.native(path.resolve(import.meta.dirname, ".."));
const entry = path.join(cwd, "node_modules", ENTRIES[tool]);
const result = spawnSync(process.execPath, [entry, ...args], { cwd, stdio: "inherit", env: process.env });
process.exit(result.status ?? 1);
