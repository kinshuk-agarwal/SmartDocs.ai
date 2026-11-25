// Regenerates the typed API contract from the FastAPI app itself:
//   1. dump app.openapi() -> src/lib/api/openapi.json   (checked by tests/test_openapi_snapshot.py)
//   2. openapi-typescript   -> src/lib/api/schema.d.ts
import { execFileSync } from "node:child_process";
import { existsSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..", "..");
const out = path.resolve(here, "..", "src", "lib", "api");
const venvPython = process.platform === "win32"
  ? path.join(root, ".venv", "Scripts", "python.exe")
  : path.join(root, ".venv", "bin", "python");
const python = existsSync(venvPython) ? venvPython : "python";

const spec = execFileSync(
  python,
  ["-c", "import json; from smartdocs_ai.main import app; print(json.dumps(app.openapi(), indent=2, sort_keys=True))"],
  { cwd: root, encoding: "utf-8", env: { ...process.env, PYTHONWARNINGS: "ignore" } },
);
writeFileSync(path.join(out, "openapi.json"), spec.trim() + "\n");
execFileSync(process.execPath, [
  path.resolve(here, "..", "node_modules", "openapi-typescript", "bin", "cli.js"),
  path.join(out, "openapi.json"), "-o", path.join(out, "schema.d.ts"),
], { stdio: "inherit" });
console.log("API contract regenerated");
