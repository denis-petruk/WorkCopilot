import { copyFileSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");
const distDir = path.join(rootDir, "dist");
const assetsDir = path.join(distDir, "assets");
const watch = process.argv.includes("--watch");

function prepareDist() {
  if (!watch) {
    rmSync(distDir, { recursive: true, force: true });
  }
  mkdirSync(assetsDir, { recursive: true });
  copyFileSync(path.join(rootDir, "index.html"), path.join(distDir, "index.html"));
}

const buildOptions = {
  entryPoints: { app: path.join(rootDir, "src", "main.tsx") },
  bundle: true,
  format: "esm",
  platform: "browser",
  target: ["es2022"],
  jsx: "automatic",
  outdir: assetsDir,
  minify: !watch,
  sourcemap: watch,
  logLevel: "info",
};

prepareDist();

if (watch) {
  const ctx = await esbuild.context(buildOptions);
  await ctx.watch();
  console.log("Watching frontend sources for changes...");
} else {
  await esbuild.build(buildOptions);
}
