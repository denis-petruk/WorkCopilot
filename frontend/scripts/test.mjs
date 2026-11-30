import { readdirSync, rmSync, mkdirSync } from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");
const testsDir = path.join(rootDir, "tests");
const outDir = path.join(rootDir, ".test-dist");

function collectTests(dir) {
  const entries = readdirSync(dir, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...collectTests(full));
    } else if (/\.test\.tsx?$/.test(entry.name)) {
      files.push(full);
    }
  }
  return files.sort();
}

const testFiles = collectTests(testsDir);
if (testFiles.length === 0) {
  console.log("No frontend test files found.");
  process.exit(0);
}

rmSync(outDir, { recursive: true, force: true });
mkdirSync(outDir, { recursive: true });

await esbuild.build({
  entryPoints: testFiles,
  bundle: true,
  format: "esm",
  platform: "node",
  target: ["node20"],
  jsx: "automatic",
  packages: "external",
  outdir: outDir,
  outbase: testsDir,
  outExtension: { ".js": ".mjs" },
  sourcemap: "inline",
  logLevel: "warning",
});

const compiled = testFiles.map((file) => {
  const rel = path.relative(testsDir, file).replace(/\.tsx?$/, ".mjs");
  return path.join(outDir, rel);
});

const result = spawnSync(process.execPath, ["--test", ...compiled], {
  cwd: rootDir,
  stdio: "inherit",
});

process.exit(result.status ?? 1);
